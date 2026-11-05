"""The shared AST walker, exercised over files written to `tmp_path`."""

from __future__ import annotations

import ast
from typing import TYPE_CHECKING

from tests.structure.walker import (
    bindings,
    calls_named,
    identifiers,
    imports_of,
    parse,
    py_files,
    where,
)

if TYPE_CHECKING:
    from pathlib import Path


def _module(tmp_path: Path, source: str, name: str = "mod.py") -> Path:
    path = tmp_path / name
    path.write_text(source)
    return path


def test_imports_of_absolute_relative_and_from(tmp_path: Path) -> None:
    path = _module(
        tmp_path, "import a.b\nfrom c.d import e\nfrom .sib import f\nfrom . import g\n"
    )
    assert imports_of(path) == {"a.b", "c.d", "c.d.e", "sib", "sib.f"}
    assert imports_of(path, include_relative=False) == {"a.b", "c.d", "c.d.e"}


def test_bindings_resolve_aliases_and_from_imports(tmp_path: Path) -> None:
    tree = parse(
        _module(
            tmp_path, "import a.b as c\nimport x.y\nfrom a import b\nfrom .r import s\n"
        )
    )
    assert bindings(tree) == {"c": "a.b", "x": "x", "b": "a.b"}


def test_calls_named_matches_attribute_and_bare_calls(tmp_path: Path) -> None:
    tree = parse(_module(tmp_path, "m.Worker()\nWorker()\nm.Other()\nWorker\n"))
    assert [call.lineno for call in calls_named(tree, "Worker")] == [1, 2]


def test_py_files_skips_excluded_parts(tmp_path: Path) -> None:
    (tmp_path / "keep").mkdir()
    (tmp_path / "skip").mkdir()
    kept = _module(tmp_path / "keep", "")
    _module(tmp_path / "skip", "")
    (tmp_path / "keep" / "notes.txt").write_text("")
    assert py_files(tmp_path, exclude=("skip",)) == [kept]
    assert len(py_files(tmp_path)) == 2


def test_identifiers_and_where(tmp_path: Path) -> None:
    path = _module(tmp_path, "def f(arg):\n    return obj.attr(kw=name)\n")
    found = set(identifiers(parse(path)))
    assert {("f", 1, True), ("arg", 1, False), ("attr", 2, False)} <= found
    assert {("obj", 2, False), ("kw", 2, False), ("name", 2, False)} <= found
    node = next(n for n in ast.walk(parse(path)) if isinstance(n, ast.Return))
    assert where(path, node) == f"{path}:2"


def test_parse_rereads_a_rewritten_file(tmp_path: Path) -> None:
    path = _module(tmp_path, "import a\n")
    assert parse(path) is parse(path)
    path.write_text("import a\nimport bb\n")
    assert imports_of(path) == {"a", "bb"}
