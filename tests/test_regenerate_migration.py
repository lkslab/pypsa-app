"""Regenerating the squashed migration with scripts/regenerate_migration.py.

The script runs as a subprocess with --versions-dir pointed at a temporary copy
of the real versions dir, so the repo tree is never touched. Its self-check
already applies the generated revision to a fresh sqlite and runs verify_schema;
these assert the file it leaves behind.
"""

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "regenerate_migration.py"
REAL_VERSIONS_DIR = REPO_ROOT / "src" / "pypsa_app" / "backend" / "alembic" / "versions"

_REVISION_RE = re.compile(r'^revision: str = "(\w+)"', re.MULTILINE)
_DOWN_REVISION_RE = re.compile(r"^down_revision: [^=]+= (.+)$", re.MULTILINE)


def _copy_versions_dir(dst: Path) -> Path:
    """A standalone copy of the real versions dir for the script to rewrite."""
    dst.mkdir(parents=True, exist_ok=True)
    for path in REAL_VERSIONS_DIR.glob("*.py"):
        shutil.copy(path, dst / path.name)
    return dst


def _run(versions_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--versions-dir", str(versions_dir)],
        capture_output=True,
        text=True,
        check=False,
    )


def _revision_files(versions_dir: Path) -> list[Path]:
    return sorted(p for p in versions_dir.glob("*.py") if p.name != "__init__.py")


def _revision_id(path: Path) -> str:
    match = _REVISION_RE.search(path.read_text())
    assert match is not None, f"no revision id in {path}"
    return match.group(1)


def test_regeneration_bumps_the_id_and_leaves_one_revision(tmp_path: Path) -> None:
    versions_dir = _copy_versions_dir(tmp_path / "versions")
    original_id = _revision_id(_revision_files(versions_dir)[0])

    result = _run(versions_dir)

    assert result.returncode == 0, result.stderr
    remaining = _revision_files(versions_dir)
    assert len(remaining) == 1
    new_id = _revision_id(remaining[0])
    assert int(new_id) == int(original_id) + 1
    down = _DOWN_REVISION_RE.search(remaining[0].read_text())
    assert down is not None
    assert down.group(1) == "None"


def test_generated_downgrade_raises_and_creates_no_drops(tmp_path: Path) -> None:
    versions_dir = _copy_versions_dir(tmp_path / "versions")

    result = _run(versions_dir)
    assert result.returncode == 0, result.stderr

    text = _revision_files(versions_dir)[0].read_text()
    assert "raise NotImplementedError" in text
    assert "op.drop_table" not in text


def test_boolean_default_renders_portably(tmp_path: Path) -> None:
    versions_dir = _copy_versions_dir(tmp_path / "versions")

    result = _run(versions_dir)
    assert result.returncode == 0, result.stderr

    text = _revision_files(versions_dir)[0].read_text()
    assert "sa.false()" in text
    assert 'sa.text("0")' not in text


def test_second_run_bumps_the_id_again(tmp_path: Path) -> None:
    versions_dir = _copy_versions_dir(tmp_path / "versions")
    original_id = _revision_id(_revision_files(versions_dir)[0])

    assert _run(versions_dir).returncode == 0
    assert _run(versions_dir).returncode == 0

    remaining = _revision_files(versions_dir)
    assert len(remaining) == 1
    assert int(_revision_id(remaining[0])) == int(original_id) + 2


def test_two_existing_revisions_is_an_error(tmp_path: Path) -> None:
    versions_dir = _copy_versions_dir(tmp_path / "versions")
    # A second revision file the squash policy forbids.
    (versions_dir / "0002_extra.py").write_text(
        _revision_files(versions_dir)[0]
        .read_text()
        .replace('revision: str = "0001"', 'revision: str = "0002"')
    )

    result = _run(versions_dir)

    assert result.returncode == 1
    assert "one" in result.stderr.lower()
    # Both files survive: the script refused before deleting anything.
    assert len(_revision_files(versions_dir)) == 2


@pytest.mark.parametrize("_run_number", [1, 2])
def test_generated_revision_applies_and_verifies(
    tmp_path: Path, _run_number: int
) -> None:
    """The script's own self-check runs verify_schema; a zero exit is that pass.

    Parametrized so the second regeneration (a bumped id) is exercised too.
    """
    versions_dir = _copy_versions_dir(tmp_path / "versions")
    for _ in range(_run_number):
        result = _run(versions_dir)
        assert result.returncode == 0, result.stderr
    # The printed path is the surviving revision file.
    assert Path(result.stdout.strip()).exists()
