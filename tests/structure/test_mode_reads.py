"""Backend code reads the deployment mode in the assembly modules only.

Reports ``path:line: rule`` for ``is-local-read`` (any ``.is_local`` attribute)
and ``mode-compare`` (``==``/``!=`` against ``settings.mode``). ``settings.py``,
``boot.py``, ``infrastructure.py`` and ``main.py`` at the backend root are
exempt.
"""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING

from tests.structure.walker import SRC_ROOT, parse, py_files

if TYPE_CHECKING:
    from pathlib import Path

EXEMPT = {"settings.py", "boot.py", "infrastructure.py", "main.py"}


def _is_settings_mode(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "mode"
        and isinstance(node.value, ast.Name)
        and node.value.id == "settings"
    )


def _exempt(path: Path) -> bool:
    return path.name in EXEMPT and path.parent.name == "backend"


def check(path: Path) -> list[str]:
    if _exempt(path):
        return []
    tree = parse(path)
    found: set[tuple[int, str]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "is_local":
            found.add((node.lineno, "is-local-read"))
        elif (
            isinstance(node, ast.Compare)
            and any(isinstance(op, (ast.Eq, ast.NotEq)) for op in node.ops)
            and any(_is_settings_mode(s) for s in [node.left, *node.comparators])
        ):
            found.add((node.lineno, "mode-compare"))
    return [f"{path}:{line}: {rule}" for line, rule in sorted(found)]


def test_mode_is_resolved_in_settings_only() -> None:
    violations = [
        v
        for p in py_files(SRC_ROOT / "pypsa_app", exclude=("knowledge",))
        for v in check(p)
    ]
    assert violations == []


def _module(tmp_path: Path, body: str, name: str = "mod.py") -> Path:
    path = tmp_path / name
    path.write_text(body)
    return path


def test_is_local_read_is_flagged(tmp_path: Path) -> None:
    path = _module(tmp_path, "if settings.is_local:\n    pass\n")
    assert f"{path}:1: is-local-read" in check(path)


def test_mode_equality_is_flagged(tmp_path: Path) -> None:
    path = _module(
        tmp_path, 'a = settings.mode == "server"\nb = settings.mode != "x"\n'
    )
    assert f"{path}:1: mode-compare" in check(path)
    assert f"{path}:2: mode-compare" in check(path)


def test_reversed_mode_comparison_is_flagged(tmp_path: Path) -> None:
    path = _module(tmp_path, 'a = "server" == settings.mode\n')
    assert f"{path}:1: mode-compare" in check(path)


def test_bare_mode_read_is_allowed(tmp_path: Path) -> None:
    path = _module(tmp_path, "report = {'mode': settings.mode}\n")
    assert check(path) == []


def test_assembly_files_are_skipped(tmp_path: Path) -> None:
    backend = tmp_path / "backend"
    backend.mkdir()
    paths = [
        _module(backend, "x = settings.is_local\n", name)
        for name in ("settings.py", "boot.py", "main.py")
    ]
    assert [v for p in paths for v in check(p)] == []


def test_same_names_below_backend_root_are_checked(tmp_path: Path) -> None:
    sub = tmp_path / "backend" / "services"
    sub.mkdir(parents=True)
    path = _module(sub, "x = settings.is_local\n", "settings.py")
    assert check(path) == [f"{path}:1: is-local-read"]
