"""The source protocol's hooks: every registered source titles and lints its own
definition, and `render.py` holds no per-source branch.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from pypsa_app.backend.schemas.charts import (
    ChartDefinition,
    ChartPayload,
    Encoding,
    SeriesSpec,
    TableData,
)
from pypsa_app.backend.services.charts import render
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.lint import table_lint
from pypsa_app.backend.services.charts.registry import SOURCES, lint_of, title_of

HOOKS = ("title", "lint", "check")


@pytest.mark.parametrize("name", sorted(SOURCES))
def test_every_source_has_the_hooks(name: str) -> None:
    for hook in HOOKS:
        assert callable(getattr(SOURCES[name], hook)), (name, hook)


def test_render_has_no_isinstance_and_imports_no_variant() -> None:
    text = Path(render.__file__).read_text()
    assert "isinstance(" not in text
    assert not re.search(
        r"^\s*(?:from .* )?import .*\b\w+Chart\b|^\s+\w+Chart,?\s*$", text, re.M
    )


def _definition(
    source: str, form: str | None, query: dict[str, object], networks: list[str]
) -> ChartDefinition:
    body: dict[str, object] = {"source": source, "query": query, "networks": networks}
    if form is not None:
        body["form"] = form
    return parse_definition(body)


def test_title_of_asks_the_source() -> None:
    compare = _definition(
        "compare", "lines", {"metric": "prices", "bus_carrier": "AC"}, ["a", "b"]
    )
    assert title_of(compare) == "Prices duration curve"
    statistics = _definition("statistics", "bar", {"metric": "optimal_capacity"}, ["a"])
    assert title_of(statistics) == "Optimal capacity"
    dispatch = _definition("dispatch", "storage", {"carrier": "battery"}, ["a"])
    assert title_of(dispatch) == "Battery dispatch"


def _table(layout: str, *, secondary: bool) -> TableData:
    specs = {"S": SeriesSpec(axis="secondary", unit="GWh")} if secondary else {}
    enc = Encoding(
        x="t",
        series="series",
        series_specs=specs,
        layout=layout,
    )
    return TableData(
        columns=["t", "series", "value"],
        rows=[["0", "P", 1.0], ["0", "S", 2.0], ["1", "P", 1.0]],
        encoding=enc,
    )


@pytest.mark.parametrize(
    ("layout", "secondary", "panels"),
    [("stacked", True, 2), ("stacked", False, 1), ("overlay", True, 1)],
)
def test_table_panels_follow_the_layout(
    layout: str, secondary: object, panels: int
) -> None:
    table = _table(layout, secondary=bool(secondary))
    lint = table_lint(ChartPayload(data=table, unit="MW"))
    assert (lint.panels, lint.series_count, lint.points) == (panels, 2, 3)
    assert lint.facet is None


def test_lint_of_dispatch_reads_the_table() -> None:
    definition = _definition("dispatch", "storage", {"carrier": "battery"}, ["a"])
    lint = lint_of(
        definition, ChartPayload(data=_table("stacked", secondary=True), unit="MW")
    )
    assert (lint.series, lint.panels) == ("series", 2)
