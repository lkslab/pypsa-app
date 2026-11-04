"""`tests/fixtures/directives.json` against the Python directive grammar.

The frontend reads the same file (`src/lib/directive/parity.test.ts`), so the two
grammars agree wherever a case here passes on both sides.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from pypsa_app.backend.schemas.directive import (
    chart_directive,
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
