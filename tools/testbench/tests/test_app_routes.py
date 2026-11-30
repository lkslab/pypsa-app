"""The client and the app double use exactly the route table."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from testbench import client as client_module
from testbench.app_routes import ROUTES, route
from tests import fake_app

_SAMPLE_ID = "00000000-0000-0000-0000-000000000000"


def _api_literals_outside(allowed_functions: set[str]) -> list[str]:
    """Every `/api/v1/` string literal in the client outside `allowed_functions`."""
    tree = ast.parse(Path(client_module.__file__).read_text())
    found: list[str] = []

    def visit(node: ast.AST, function: str | None) -> None:
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            function = node.name
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and "/api/v1/" in node.value
            and function not in allowed_functions
        ):
            found.append(f"{function}: {node.value}")
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(tree, None)
    return found


def _sample_paths() -> list[str]:
    params = dict.fromkeys(
        ("project_id", "session_id", "report_id", "run_id", "scope_kind"), _SAMPLE_ID
    )
    return [route(name, **params) for name in ROUTES]


def _fake_patterns() -> dict[str, re.Pattern[str]]:
    return {
        name: value
        for name, value in vars(fake_app).items()
        if isinstance(value, re.Pattern) and value.pattern.startswith("^/api/v1/")
    }


def test_route_formats_the_template_and_rejects_an_unknown_name() -> None:
    assert route("session_view", session_id="x").endswith("/agent/sessions/x")
    with pytest.raises(KeyError):
        route("nope")


def test_the_client_builds_every_url_through_route() -> None:
    assert _api_literals_outside(set()) == []


def test_every_route_the_fake_matches_is_a_table_entry() -> None:
    paths = _sample_paths()
    patterns = _fake_patterns()
    unknown = [
        name
        for name, pattern in patterns.items()
        if not any(pattern.match(path) for path in paths)
    ]
    assert unknown == []


def test_the_fake_no_longer_serves_the_removed_turn_routes() -> None:
    sid = _SAMPLE_ID
    removed = [f"/api/v1/agent/sessions/{sid}/events"]
    for pattern in _fake_patterns().values():
        assert not any(pattern.match(path) for path in removed)
