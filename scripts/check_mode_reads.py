"""Fail when backend code reads the deployment mode outside the assembly modules.

Reports ``path:line: rule`` for ``is-local-read`` (any ``.is_local`` attribute)
and ``mode-compare`` (``==``/``!=`` against ``settings.mode``). Mode is resolved
into capability properties in ``Settings``; ``settings.py``, ``boot.py`` and
``main.py`` at the backend root are exempt. Scans ``src/pypsa_app`` (minus the
knowledge submodule) by default. Stdlib only.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent.parent / "src" / "pypsa_app"
KNOWLEDGE_DIR = SRC_DIR / "knowledge"
EXEMPT = {"settings.py", "boot.py", "main.py"}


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
    tree = ast.parse(path.read_text(), filename=str(path))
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


def main(argv: list[str]) -> int:
    paths = [Path(a) for a in argv] or sorted(
        p for p in SRC_DIR.rglob("*.py") if KNOWLEDGE_DIR not in p.parents
    )
    violations = [v for p in paths for v in check(p)]
    for v in violations:
        print(v)  # noqa: T201
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
