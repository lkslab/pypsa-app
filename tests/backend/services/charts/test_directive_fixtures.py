"""`tests/fixtures/directives.json` against the Python directive grammar.

The frontend reads the same file (`src/lib/directive/parity.test.ts`), so the two
grammars agree wherever a case here passes on both sides.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from pypsa_app.backend.agent.events import _build_part
from pypsa_app.backend.schemas.agent import ChartPart
from pypsa_app.backend.schemas.directive import (
    chart_directive,
    definition_payload,
    entity_ref,
    format_attrs,
    leaf_line,
    parse_attrs,
    parse_entity_ref_offsets,
    parse_leaf_lines,
)
from pypsa_app.backend.services.charts.definition import parse_definition

FIXTURES: dict[str, Any] = json.loads(
    (Path(__file__).parents[3] / "fixtures" / "directives.json").read_text()
)


@pytest.mark.parametrize("case", FIXTURES["attrs"], ids=lambda c: c["src"])
def test_attrs(case: dict[str, Any]) -> None:
    assert parse_attrs(case["src"]) == case["attrs"]
    assert format_attrs(case["attrs"]) == case["canonical"]
    assert parse_attrs(case["canonical"]) == case["attrs"]


@pytest.mark.parametrize("case", FIXTURES["leaves"], ids=lambda c: c["line"])
def test_leaves(case: dict[str, Any]) -> None:
    [leaf] = parse_leaf_lines(case["line"], case["name"])
    assert leaf.offset == 0
    assert leaf.attrs == case["attrs"]
    assert leaf_line(case["name"], case["attrs"]) == case["canonical"]


@pytest.mark.parametrize("case", FIXTURES["refs"], ids=lambda c: c["text"])
def test_refs(case: dict[str, Any]) -> None:
    assert parse_entity_ref_offsets(case["text"]) == [(0, (case["kind"], case["id"]))]
    assert entity_ref(case["kind"], case["id"]) == case["canonical"]
    assert parse_entity_ref_offsets(case["canonical"]) == [
        (0, (case["kind"], case["id"]))
    ]


@pytest.mark.parametrize("text", FIXTURES["literals"])
def test_literals_are_not_refs(text: str) -> None:
    assert parse_entity_ref_offsets(text) == []


@pytest.mark.parametrize("case", FIXTURES["charts"], ids=lambda c: c["line"])
def test_charts(case: dict[str, Any]) -> None:
    line = chart_directive(parse_definition(case["definition"]), case["frame"])
    assert line == case["line"]
    [leaf] = parse_leaf_lines(line, "chart")
    assert leaf.attrs == case["attrs"]


def _tool_part(raw: dict[str, Any]) -> ChartPart:
    """The part a `create_chart` result becomes on the production path."""
    result = {
        "definition": definition_payload(parse_definition(raw)),
        "title": "t",
        "project_id": UUID(int=1),
    }
    built = _build_part(ChartPart, result)
    assert built is not None
    assert isinstance(built.part, ChartPart)
    return built.part


def test_chart_part_definitions_snapshot() -> None:
    """The definitions the client receives; `chartDirective` turns them to `line`."""
    snapshot = json.loads(
        (
            Path(__file__).parents[3] / "fixtures" / "chart_part_definitions.json"
        ).read_text()
    )
    dumped = {
        case["line"]: _tool_part(case["definition"]).model_dump(mode="json")[
            "definition"
        ]
        for case in FIXTURES["charts"]
    }
    assert dumped == snapshot
