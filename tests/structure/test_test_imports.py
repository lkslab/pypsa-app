"""No test module imports another test module or a conftest.

Shared pieces live in `tests/support` or a package-local `helpers.py`, so a
test file stays a leaf: renaming or deleting it never breaks a sibling.
"""

from __future__ import annotations

import ast
import re
from typing import TYPE_CHECKING

from tests.structure.walker import TESTS_ROOT, parse, py_files, where

if TYPE_CHECKING:
    from pathlib import Path

FORBIDDEN = re.compile(r"^tests\.(.+\.)?(test_[a-z0-9_]+|conftest)$")


def _imported(node: ast.Import | ast.ImportFrom, package: tuple[str, ...]) -> set[str]:
    """Absolute dotted names `node` imports; `package` is the importing module's
    package parts, against which a relative import resolves."""
    if isinstance(node, ast.Import):
        return {alias.name for alias in node.names}
    base = list(package[: len(package) - (node.level - 1)]) if node.level else []
    if node.module:
        base.append(node.module)
    prefix = ".".join(base)
    if not prefix:
        return set()
    return ({prefix} if node.module else set()) | {
        f"{prefix}.{alias.name}" for alias in node.names
    }


def offending_imports(root: Path) -> list[str]:
    """`path:line -> module` for every import of a test module or conftest."""
    found = []
    for path in py_files(root):
        package = path.relative_to(root).parent.parts
        if package[:1] != ("tests",):
            package = ("tests", *package)
        for node in ast.walk(parse(path)):
            if isinstance(node, ast.Import | ast.ImportFrom):
                found.extend(
                    f"{where(path, node)} -> {module}"
                    for module in sorted(_imported(node, package))
                    if FORBIDDEN.match(module)
                )
    return found


def test_no_test_module_imports_another() -> None:
    assert offending_imports(TESTS_ROOT) == []


def test_planted_import_is_reported(tmp_path: Path) -> None:
    pkg = tmp_path / "tests" / "pkg"
    pkg.mkdir(parents=True)
    (pkg / "test_a.py").write_text("X = 1\n")
    (pkg / "test_b.py").write_text(
        '"""Planted."""\n\n'
        "from tests.pkg.test_a import X\n"
        "from tests.pkg import conftest\n"
        "from .test_a import X as Y\n"
    )

    assert offending_imports(tmp_path) == [
        f"{pkg / 'test_b.py'}:3 -> tests.pkg.test_a",
        f"{pkg / 'test_b.py'}:4 -> tests.pkg.conftest",
        f"{pkg / 'test_b.py'}:5 -> tests.pkg.test_a",
    ]
