"""Routes hold no ORM or session work.

Reports ``path:line: rule`` for ``sqlalchemy-import`` (anything but
``from sqlalchemy.orm import Session``) and ``session-call`` (an attribute call
on a ``Session`` parameter, or any attribute access on one, which also catches
bound methods like ``db.add`` and aliases like ``s = db``), ``schema-call``
(a call to, or an attribute call on, a name or module imported from
``pypsa_app.backend.schemas``, however aliased) and ``response-model`` (a
``response_model`` keyword on a decorator call).
"""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING

from tests.structure.walker import SRC_ROOT, dotted, parse, py_files

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

BACKEND_ROOT = SRC_ROOT / "pypsa_app" / "backend"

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
        name = dotted(node.func)
        if name and (name.split(".")[0] in schemas or _in_schemas(name)):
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
    tree = parse(path)
    found = set(_walk(tree, frozenset()))
    found.update(_schema_rules(tree))
    return [f"{path}:{line}: {rule}" for line, rule in sorted(found)]


def test_routes_hold_no_orm_or_session_work() -> None:
    violations = [
        v for p in py_files(BACKEND_ROOT / "api" / "routes") for v in check(p)
    ]
    assert violations == []


def _route(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "route.py"
    path.write_text(body)
    return path


def test_commit_in_route_is_flagged(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        "from sqlalchemy.orm import Session\n"
        "def handler(db: Session) -> None:\n"
        "    db.commit()\n",
    )
    assert f"{path}:3: session-call" in check(path)


def test_sqlalchemy_import_is_flagged(tmp_path: Path) -> None:
    path = _route(tmp_path, "from sqlalchemy import select\n")
    assert f"{path}:1: sqlalchemy-import" in check(path)


def test_get_in_helper_is_flagged(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        "from typing import Annotated\n"
        "from sqlalchemy.orm import Session\n"
        "async def handler(db: Session) -> None:\n"
        "    def helper(s: Annotated[Session, 1]) -> None:\n"
        "        s.get(object, 1)\n",
    )
    assert f"{path}:5: session-call" in check(path)


def test_passing_db_to_service_is_clean(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        "from sqlalchemy.orm import Session\n"
        "def handler(db: Session = Depends(get_db)) -> None:\n"
        "    service.do(db)\n",
    )
    assert check(path) == []


def test_aliased_session_is_flagged(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        "from sqlalchemy.orm import Session\n"
        "def handler(db: Session) -> None:\n"
        "    s = db\n"
        "    s.commit()\n",
    )
    assert f"{path}:4: session-call" in check(path)


def test_uncalled_bound_method_is_flagged(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        "from sqlalchemy.orm import Session\n"
        "def handler(db: Session, items: list) -> None:\n"
        "    list(map(db.add, items))\n",
    )
    assert f"{path}:3: session-call" in check(path)


def test_lambda_parameter_shadows_session(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        "from sqlalchemy.orm import Session\n"
        "def handler(db: Session) -> None:\n"
        "    f = lambda db: db.thing\n",
    )
    assert check(path) == []


_IMPORT = "from pypsa_app.backend.schemas.project import Schema, Params\n"


def test_schema_construction_is_flagged(tmp_path: Path) -> None:
    path = _route(tmp_path, _IMPORT + "def handler(x):\n    return Schema(x=1)\n")
    assert f"{path}:3: schema-call" in check(path)


def test_schema_model_validate_is_flagged(tmp_path: Path) -> None:
    path = _route(
        tmp_path, _IMPORT + "def handler(row):\n    return Schema.model_validate(row)\n"
    )
    assert f"{path}:3: schema-call" in check(path)


def test_schema_call_through_a_module_alias_is_flagged(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        "import pypsa_app.backend.schemas.runs as s\n"
        "def handler():\n"
        "    return s.RunOut()\n",
    )
    assert f"{path}:3: schema-call" in check(path)


def test_schema_call_through_the_schemas_package_is_flagged(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        "from pypsa_app.backend import schemas\n"
        "def handler():\n"
        "    return schemas.runs.RunOut()\n",
    )
    assert f"{path}:3: schema-call" in check(path)


def test_response_model_is_flagged(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        "@router.get('/', response_model=X)\ndef handler():\n    return 1\n",
    )
    assert f"{path}:1: response-model" in check(path)


def test_schema_annotations_and_params_are_clean(tmp_path: Path) -> None:
    path = _route(
        tmp_path,
        _IMPORT
        + "from typing import Annotated\n"
        + "def handler(\n"
        + "    q: Annotated[Params, Query()], p: Params = Depends()\n"
        + ") -> Schema:\n"
        + "    return service.do(q)\n",
    )
    assert check(path) == []
