"""The one AST walker the structure rules are built from.

Every rule reads source through `parse`, so a module is checked without being
imported (no side effects, no optional dependencies) and each file is parsed
once per session however many rules look at it.
"""

from __future__ import annotations

import ast
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"
TESTS_ROOT = REPO_ROOT / "tests"


def py_files(root: Path, *, exclude: tuple[str, ...] = ()) -> list[Path]:
    """The `.py` files under `root`, sorted, minus any with an `exclude` part
    in its path relative to `root`."""
    return sorted(
        path
        for path in root.rglob("*.py")
        if not set(exclude).intersection(path.relative_to(root).parts)
    )


@cache
def _parse(path: Path, mtime_ns: int, size: int) -> ast.Module:
    del mtime_ns, size
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def parse(path: Path) -> ast.Module:
    """The module tree of `path`, memoized per path until the file changes."""
    stat = path.stat()
    return _parse(path, stat.st_mtime_ns, stat.st_size)


def imports_of(path: Path, *, include_relative: bool = True) -> set[str]:
    """The dotted module names `path` imports, via `import` and `from ... import`.

    Returns the module named in the statement itself (`import a.b` -> `"a.b"`,
    `from a.b import c` -> `"a.b"`), plus, for a `from` import, each imported
    name appended to it (`from a.b import c` -> also `"a.b.c"`), so `from
    pypsa_app.backend import api` is caught by a rule matching
    `pypsa_app.backend.api`, not just one matching the bare package.
    """
    modules: set[str] = set()
    for node in ast.walk(parse(path)):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif (
            isinstance(node, ast.ImportFrom)
            and node.module
            and (include_relative or node.level == 0)
        ):
            modules.add(node.module)
            modules.update(f"{node.module}.{alias.name}" for alias in node.names)
    return modules


def names_and_attrs_of(path: Path) -> set[str]:
    """Every bare name (`ast.Name.id`) and attribute (`ast.Attribute.attr`) in
    `path`, so a rule can prove an identifier never appears however it is reached."""
    found: set[str] = set()
    for node in ast.walk(parse(path)):
        if isinstance(node, ast.Name):
            found.add(node.id)
        elif isinstance(node, ast.Attribute):
            found.add(node.attr)
    return found


def bindings(tree: ast.AST) -> dict[str, str]:
    """Each local name an absolute import binds, mapped to its dotted origin."""
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    bound[alias.asname] = alias.name
                else:
                    root = alias.name.split(".")[0]
                    bound[root] = root
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                bound[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return bound


def dotted(node: ast.AST) -> str | None:
    """`a.b.c` for a chain of attributes on a bare name, else None."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def calls_named(tree: ast.AST, name: str) -> list[ast.Call]:
    """Every call of `name`, as a bare name or as any object's attribute."""
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Name) and node.func.id == name)
            or (isinstance(node.func, ast.Attribute) and node.func.attr == name)
        )
    ]


def identifiers(tree: ast.AST) -> Iterator[tuple[str, int, bool]]:
    """Every identifier as `(name, line, is_definition)`: def and class names
    are definitions; names, attributes, parameters and keywords are not."""
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            yield node.name, node.lineno, True
        elif isinstance(node, ast.Name):
            yield node.id, node.lineno, False
        elif isinstance(node, ast.Attribute):
            yield node.attr, node.lineno, False
        elif isinstance(node, ast.arg):
            yield node.arg, node.lineno, False
        elif isinstance(node, ast.keyword) and node.arg:
            yield node.arg, node.value.lineno, False


def where(path: Path, node: ast.AST) -> str:
    """`path:line` for `node`, the path relative to the repo when inside it."""
    shown = path.relative_to(REPO_ROOT) if path.is_relative_to(REPO_ROOT) else path
    return f"{shown}:{getattr(node, 'lineno', 0)}"
