from __future__ import annotations

import hashlib
import re
from pathlib import Path

import pytest

from runner.errors import EnvInstallError
from runner.pixi import (
    LOCK_FILES,
    PIXI_RELEASE_BASE,
    PIXI_VERSION,
    env_files,
    lock_hash,
)

DOCKERFILE = Path(__file__).resolve().parents[2] / "Dockerfile"


def test_pin_matches_the_dockerfile():
    if not DOCKERFILE.exists():
        pytest.skip("no repository Dockerfile (installed wheel)")
    pins = re.findall(
        r"^ARG PIXI_VERSION=(\S+)\s*$", DOCKERFILE.read_text(), flags=re.MULTILINE
    )
    assert pins == [PIXI_VERSION]


def test_release_base_is_the_github_asset_host():
    assert PIXI_RELEASE_BASE == "https://github.com/prefix-dev/pixi/releases/download"


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def test_lock_hash_is_none_without_a_lockfile(tmp_path: Path):
    (tmp_path / "pixi.toml").write_text("x")
    assert lock_hash(tmp_path) is None


def test_lock_hash_skips_missing_manifests(tmp_path: Path):
    (tmp_path / "pixi.lock").write_bytes(b"lock")
    listing = f"{_digest('lock')}  pixi.lock\n"
    assert lock_hash(tmp_path) == _digest(listing)


def test_lock_hash_orders_by_lock_files(tmp_path: Path):
    for name in LOCK_FILES:
        (tmp_path / name).write_bytes(name.encode())
    listing = "".join(f"{_digest(n)}  {n}\n" for n in LOCK_FILES)
    assert lock_hash(tmp_path) == _digest(listing)


def test_lock_hash_changes_with_a_manifest_edit(tmp_path: Path):
    (tmp_path / "pixi.lock").write_bytes(b"lock")
    before = lock_hash(tmp_path)
    (tmp_path / "pixi.toml").write_text("[project]\n")
    assert lock_hash(tmp_path) != before


def _vendored(workdir: Path, manifest: str) -> None:
    (workdir / "pixi.lock").write_bytes(b"lock")
    (workdir / "pixi.toml").write_text(manifest)
    pkg = workdir / "vendor" / "x"
    (pkg / "src" / "__pycache__").mkdir(parents=True)
    (pkg / "pyproject.toml").write_text("[project]\n")
    (pkg / "src" / "x.py").write_text("a = 1\n")
    (pkg / "src" / "__pycache__" / "x.pyc").write_bytes(b"pyc")


def test_env_files_lists_a_path_dependency_tree(tmp_path: Path):
    _vendored(tmp_path, '[pypi-dependencies]\nx = { path = "vendor/x" }\n')
    assert env_files(tmp_path) == [
        "pixi.lock",
        "pixi.toml",
        "vendor/x/pyproject.toml",
        "vendor/x/src/x.py",
    ]


@pytest.mark.parametrize(
    "manifest",
    [
        '[dependencies]\nx = { path = "vendor/x" }\n',
        '[feature.dev.pypi-dependencies]\nx = { path = "vendor/x" }\n',
        '[target.linux-64.dependencies]\nx = { path = "vendor/x" }\n',
        '[feature.dev.target.linux-64.pypi-dependencies]\nx = { path = "./vendor/x" }\n',
    ],
    ids=["dependencies", "feature", "target", "feature-target"],
)
def test_env_files_finds_path_dependencies_in_every_table(
    tmp_path: Path, manifest: str
):
    _vendored(tmp_path, manifest)
    assert "vendor/x/src/x.py" in env_files(tmp_path)


def test_env_files_reads_tool_pixi_of_pyproject(tmp_path: Path):
    _vendored(tmp_path, "")
    (tmp_path / "pixi.toml").unlink()
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pixi.pypi-dependencies]\nx = { path = "vendor/x" }\n'
    )
    assert "vendor/x/src/x.py" in env_files(tmp_path)


def test_lock_hash_changes_with_a_vendored_file(tmp_path: Path):
    _vendored(tmp_path, '[pypi-dependencies]\nx = { path = "vendor/x" }\n')
    before = lock_hash(tmp_path)
    (tmp_path / "vendor" / "x" / "src" / "x.py").write_text("a = 2\n")
    assert lock_hash(tmp_path) != before


@pytest.mark.parametrize(
    "path", ["/etc", "../outside", "vendor/../../outside"], ids=["abs", "up", "deep"]
)
def test_env_files_refuses_a_path_outside_the_workdir(tmp_path: Path, path: str):
    workdir = tmp_path / "w"
    workdir.mkdir()
    (tmp_path / "outside").mkdir()
    _vendored(workdir, f'[pypi-dependencies]\nx = {{ path = "{path}" }}\n')
    with pytest.raises(EnvInstallError, match="x points outside the workflow"):
        env_files(workdir)


def test_env_files_refuses_a_symlinked_path_dependency(tmp_path: Path):
    _vendored(tmp_path, '[pypi-dependencies]\nx = { path = "link" }\n')
    (tmp_path / "link").symlink_to(tmp_path / "vendor" / "x")
    with pytest.raises(EnvInstallError, match="symlink"):
        env_files(tmp_path)


def test_env_files_refuses_a_symlink_under_a_path_dependency(tmp_path: Path):
    _vendored(tmp_path, '[pypi-dependencies]\nx = { path = "vendor/x" }\n')
    (tmp_path / "secret").write_text("s")
    (tmp_path / "vendor" / "x" / "leak").symlink_to(tmp_path / "secret")
    with pytest.raises(EnvInstallError, match="symlink"):
        env_files(tmp_path)
