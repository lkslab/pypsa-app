"""The mode-reads gate flags `is_local` reads and `settings.mode` comparisons."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check_mode_reads.py"


def _run(*paths: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *map(str, paths)],
        capture_output=True,
        text=True,
        check=False,
    )


def _module(tmp_path: Path, body: str, name: str = "mod.py") -> Path:
    path = tmp_path / name
    path.write_text(body)
    return path


def test_is_local_read_is_flagged(tmp_path: Path) -> None:
    path = _module(tmp_path, "if settings.is_local:\n    pass\n")
    result = _run(path)
    assert result.returncode == 1
    assert f"{path}:1: is-local-read" in result.stdout


def test_mode_equality_is_flagged(tmp_path: Path) -> None:
    path = _module(
        tmp_path, 'a = settings.mode == "server"\nb = settings.mode != "x"\n'
    )
    result = _run(path)
    assert result.returncode == 1
    assert f"{path}:1: mode-compare" in result.stdout
    assert f"{path}:2: mode-compare" in result.stdout


def test_reversed_mode_comparison_is_flagged(tmp_path: Path) -> None:
    path = _module(tmp_path, 'a = "server" == settings.mode\n')
    result = _run(path)
    assert result.returncode == 1
    assert f"{path}:1: mode-compare" in result.stdout


def test_bare_mode_read_is_allowed(tmp_path: Path) -> None:
    path = _module(tmp_path, "report = {'mode': settings.mode}\n")
    result = _run(path)
    assert result.returncode == 0, result.stdout


def test_assembly_files_are_skipped(tmp_path: Path) -> None:
    backend = tmp_path / "backend"
    backend.mkdir()
    paths = [
        _module(backend, "x = settings.is_local\n", name)
        for name in ("settings.py", "boot.py", "main.py")
    ]
    result = _run(*paths)
    assert result.returncode == 0, result.stdout


def test_same_names_below_backend_root_are_checked(tmp_path: Path) -> None:
    sub = tmp_path / "backend" / "services"
    sub.mkdir(parents=True)
    path = _module(sub, "x = settings.is_local\n", "settings.py")
    assert _run(path).returncode == 1


def test_real_backend_tree_is_clean() -> None:
    result = _run()
    assert result.returncode == 0, result.stdout
