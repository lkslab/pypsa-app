"""The encoding's facet rules: the column must be a dimension of the frame, at
most `MAX_PANELS` panel values are drawn, and the lint counts the panels.
"""

from __future__ import annotations

import pandas as pd
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import ChartPayload, StatisticsChart
from pypsa_app.backend.services.charts.encoding import assign_encoding, table_data
from pypsa_app.backend.services.charts.limits import MAX_PANELS
from pypsa_app.backend.services.charts.registry import lint_of
from recordstats import StatisticsParams
from tests.backend.services.charts.helpers import synthetic


def _bar_frame(panels: list[str] | None = None) -> pd.DataFrame:
    rows = []
    for k, panel in enumerate(panels or ["a", "b", "c"]):
        for carrier, value in (("wind", 3.0 + k), ("solar", 7.0 * (k + 1))):
            rows.append({"bus": panel, "carrier": carrier, "value": value})
    return pd.DataFrame(rows)


def test_max_panels_is_nine() -> None:
    assert MAX_PANELS == 9


def test_more_than_max_panels_is_refused() -> None:
    panels = [f"n{i}" for i in range(MAX_PANELS + 1)]
    with pytest.raises(UnprocessableError) as err:
        assign_encoding(
            *synthetic(_bar_frame(panels), groupby=["bus", "carrier"]),
            facet="bus",
        )
    assert err.value.detail == (
        "10 panels on 'bus' exceed the 9 a chart draws; filter bus to fewer values"
    )


def test_max_panels_pass() -> None:
    panels = [f"n{i}" for i in range(MAX_PANELS)]
    data, enc, _ = assign_encoding(
        *synthetic(_bar_frame(panels), groupby=["bus", "carrier"]), facet="bus"
    )
    assert enc.facet == "bus"
    assert data["bus"].nunique() == MAX_PANELS


def test_a_facet_outside_the_frame_is_refused_naming_the_dimensions() -> None:
    with pytest.raises(UnprocessableError) as err:
        assign_encoding(
            *synthetic(_bar_frame(), groupby=["bus", "carrier"]), facet="country"
        )
    assert err.value.detail == (
        "facet 'country' is not a dimension of this statistic, its dimensions: "
        "bus, carrier; add country to groupby to facet by it"
    )


def test_the_facet_column_stays_in_the_table_and_the_encoding() -> None:
    frame, enc, _ = assign_encoding(
        *synthetic(_bar_frame(), groupby=["bus", "carrier"]), facet="bus"
    )
    table = table_data(frame, enc)
    assert table.columns == ["bus", "carrier", "value"]
    assert table.encoding.model_dump(
        exclude={"series_specs", "reference_lines", "layout"}
    ) == {
        "x": "carrier",
        "series": None,
        "time": False,
        "facet": "bus",
    }
    assert [row[0] for row in table.rows] == ["a", "a", "b", "b", "c", "c"]


def test_the_lint_counts_panels_series_and_rows_from_the_table() -> None:
    frame, enc, _ = assign_encoding(
        *synthetic(_bar_frame(["z", "a", "m"]), groupby=["bus", "carrier"]),
        facet="bus",
    )
    definition = StatisticsChart(
        source="statistics",
        query=StatisticsParams(metric="installed_capacity", groupby=["bus", "carrier"]),
        networks=["n"],
        facet="bus",
    )
    lint = lint_of(definition, ChartPayload(data=table_data(frame, enc), unit="MW"))
    assert (lint.x, lint.series, lint.facet) == ("carrier", None, "bus")
    assert (lint.panels, lint.series_count, lint.points) == (3, 1, 6)
    assert lint.notes == [
        "3 panels by bus (at most 9); each panel: x=carrier, series=None"
    ]
