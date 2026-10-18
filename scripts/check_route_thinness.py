"""Fail when a route module does ORM or session work.

Reports ``path:line: rule`` for ``sqlalchemy-import`` (anything but
``from sqlalchemy.orm import Session``) and ``session-call`` (an attribute call
on a ``Session`` parameter, or any attribute access on one, which also catches
bound methods like ``db.add`` and aliases like ``s = db``), ``schema-call``
(a call to, or an attribute call on, a name or module imported from
``pypsa_app.backend.schemas``, however aliased) and ``response-model`` (a
``response_model`` keyword on a decorator call). Scans ``api/routes`` by
default. Stdlib only.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterator

ROUTES_DIR = (
    Path(__file__).resolve().parent.parent
    / "src"
    / "pypsa_app"
    / "backend"
    / "api"
    / "routes"
)

# Exempt from the schema rules only, the backchannel still builds schemas (#285).
SCHEMA_RULE_DEBT = ("api/routes/agent/backchannel/",)
SCHEMAS_MODULE = "pypsa_app.backend.schemas"


def _in_schemas(module: str) -> bool:
    return module == SCHEMAS_MODULE or module.startswith(SCHEMAS_MODULE + ".")


def _schema_names(tree: ast.AST) -> frozenset[str]:
    """Names bound to the schemas package or anything in it by an import."""
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 0:
            module = node.module or ""
            if _in_schemas(module):
                names.update(a.asname or a.name for a in node.names)
            elif module == SCHEMAS_MODULE.rpartition(".")[0]:
                names.update(
                    a.asname or a.name for a in node.names if a.name == "schemas"
                )
        elif isinstance(node, ast.Import):
            names.update(
                a.asname for a in node.names if a.asname and _in_schemas(a.name)
            )
    return frozenset(names)


def _dotted(node: ast.expr) -> str:
    """``a.b.c`` for a chain of attributes ending in a name, else ``""``."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return ""
    return ".".join([node.id, *reversed(parts)])


def _schema_rules(tree: ast.AST) -> Iterator[tuple[int, str]]:
    schemas = _schema_names(tree)
    decorators = {
        id(d)
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
        for d in node.decorator_list
    }
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        dotted = _dotted(node.func)
        if dotted and (dotted.split(".")[0] in schemas or _in_schemas(dotted)):
            yield node.lineno, "schema-call"
        if id(node) in decorators and any(
            kw.arg == "response_model" for kw in node.keywords
        ):
            yield node.lineno, "response-model"


def _is_session(annotation: ast.expr | None) -> bool:
    """True for ``Session``, ``orm.Session`` and ``Annotated[Session, ...]``."""
    if annotation is None:
        return False
    if isinstance(annotation, ast.Constant) and isinstance(annotation.value, str):
        try:
            annotation = ast.parse(annotation.value, mode="eval").body
        except SyntaxError:
            return False
    if isinstance(annotation, ast.Name):
        return annotation.id == "Session"
    if isinstance(annotation, ast.Attribute):
        return annotation.attr == "Session"
    if isinstance(annotation, ast.Subscript):
        base = annotation.value
        name = base.id if isinstance(base, ast.Name) else getattr(base, "attr", "")
        if name == "Annotated":
            inner = annotation.slice
            first = inner.elts[0] if isinstance(inner, ast.Tuple) else inner
            return _is_session(first)
    return False


def _session_params(func: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    args = func.args
    every = [*args.posonlyargs, *args.args, *args.kwonlyargs]
    if args.vararg:
        every.append(args.vararg)
    if args.kwarg:
        every.append(args.kwarg)
    return {a.arg for a in every if _is_session(a.annotation)}


def _arg_names(args: ast.arguments) -> set[str]:
    every = [*args.posonlyargs, *args.args, *args.kwonlyargs]
    if args.vararg:
        every.append(args.vararg)
    if args.kwarg:
        every.append(args.kwarg)
    return {a.arg for a in every}


def _with_aliases(body: ast.AST, sessions: frozenset[str]) -> frozenset[str]:
    """Add names bound by plain ``name = <session name>`` assignments in ``body``."""
    found = set(sessions)
    changed = True
    while changed:
        changed = False
        for sub in ast.walk(body):
            if isinstance(sub, ast.Assign):
                targets, value = sub.targets, sub.value
            elif isinstance(sub, (ast.AnnAssign, ast.NamedExpr)) and sub.value:
                targets, value = [sub.target], sub.value
            else:
                continue
            if isinstance(value, ast.Name) and value.id in found:
                for target in targets:
                    if isinstance(target, ast.Name) and target.id not in found:
                        found.add(target.id)
                        changed = True
    return frozenset(found)


def _walk(node: ast.AST, sessions: frozenset[str]) -> Iterator[tuple[int, str]]:
    """Yield violations, carrying session parameter names into nested scopes."""
    if isinstance(node, ast.Import):
        for alias in node.names:
            if alias.name.split(".")[0] == "sqlalchemy":
                yield node.lineno, "sqlalchemy-import"
    elif isinstance(node, ast.ImportFrom):
        if (node.module or "").split(".")[0] == "sqlalchemy" and not (
            node.module == "sqlalchemy.orm"
            and all(a.name == "Session" for a in node.names)
        ):
            yield node.lineno, "sqlalchemy-import"
    elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        # A parameter shadows an outer session name unless it is one itself.
        sessions = frozenset((sessions - _arg_names(node.args)) | _session_params(node))
        sessions = _with_aliases(node, sessions)
    elif isinstance(node, ast.Lambda):
        sessions = sessions - _arg_names(node.args)
    elif (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id in sessions
    ):
        yield node.lineno, "session-call"
    for child in ast.iter_child_nodes(node):
        yield from _walk(child, sessions)


def check(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(), filename=str(path))
    found = set(_walk(tree, frozenset()))
    posix = path.resolve().as_posix()
    if not any(prefix in posix for prefix in SCHEMA_RULE_DEBT):
        found.update(_schema_rules(tree))
    return [f"{path}:{line}: {rule}" for line, rule in sorted(found)]


def main(argv: list[str]) -> int:
    paths = [Path(a) for a in argv] or sorted(ROUTES_DIR.rglob("*.py"))
    violations = [v for p in paths for v in check(p)]
    for v in violations:
        print(v)  # noqa: T201
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
