"""Named gallery cases: one chart each, `(source, form, parity fixture, query)`.

A case is named `<source>.<form>[.<variant>]`, which is also its fixture file
under `frontend/app/src/features/charts/gallery/fixtures/`.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

import pytest

from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
    from _pytest.mark import ParameterSet


INPUTS = Path(__file__).parent / "gallery_inputs"


class GalleryCase(NamedTuple):
    """One chart to draw: its source and form, the fixture it runs on and its query.

    A file case has no fixture: it draws the `files` of `gallery_inputs`.
    """

    name: str
    source: str
    form: str
    fixture: str | None
    query: dict[str, Any]
    facet: str | None = None
    extras: dict[str, object] = {}  # noqa: RUF012
    """Further definition fields (`marks`) merged into the definition."""
    files: tuple[str, ...] = ()
    """Gallery input files the chart binds, relative to `gallery_inputs`."""


_CAPACITY = {"metric": "installed_capacity", "groupby": ["carrier"]}
_BALANCE = {
    "metric": "energy_balance",
    "groupby": ["carrier"],
    "filters": {"bus_carrier": "AC"},
}

# The time forms want the time axis kept, which `groupby_time: none` does.
_NO_TIME = {**_BALANCE, "groupby_time": "none"}

GALLERY_CASES: tuple[GalleryCase, ...] = (
    # the statistics source, every generic form
    GalleryCase("statistics.bar", "statistics", "bar", "ac_dc_meshed", dict(_CAPACITY)),
    GalleryCase(
        "statistics.stacked_bar",
        "statistics",
        "stacked_bar",
        "storage_hvdc",
        {"metric": "optimal_capacity", "groupby": ["bus_carrier", "carrier"]},
    ),
    # one panel per network, the facet the agent reaches for first
    GalleryCase(
        "statistics.stacked_bar.facet",
        "statistics",
        "stacked_bar",
        "comparison",
        {"metric": "optimal_capacity", "groupby": ["carrier"]},
        "network",
    ),
    GalleryCase(
        "statistics.line", "statistics", "line", "ac_dc_meshed", dict(_BALANCE)
    ),
    GalleryCase(
        "statistics.area", "statistics", "area", "ac_dc_meshed", dict(_BALANCE)
    ),
    # the presentation knobs: a style block, and a patch that only has to render
    GalleryCase(
        "statistics.bar.styled",
        "statistics",
        "bar",
        "ac_dc_meshed",
        {"metric": "installed_capacity", "groupby": ["bus_carrier", "carrier"]},
        extras={
            "style": {
                "colors": {"gas": "#b5651d", "wind": "teal"},
                "axes": {"y": {"max": 400000}},
                "sort": "desc",
                "legend": "right",
                "height": 480,
                "lines": [{"value": 200000, "axis": "y", "label": "Target"}],
            }
        },
    ),
    GalleryCase(
        "statistics.line.patched",
        "statistics",
        "line",
        "ac_dc_meshed",
        dict(_NO_TIME),
        extras={
            "echarts": {
                "series": [
                    {
                        "name": "wind",
                        "lineStyle": {"type": "dashed"},
                        "areaStyle": {"opacity": 0.2},
                    }
                ],
                "xAxis": {"name": "Snapshot"},
                "grid": {"right": 80, "top": 48},
            }
        },
    ),
    # multi-network comparison
    GalleryCase(
        "statistics.bar.multi_network",
        "statistics",
        "bar",
        "comparison",
        dict(_CAPACITY),
    ),
    # the two time forms
    GalleryCase(
        "statistics.duration_curve",
        "statistics",
        "duration_curve",
        "ac_dc_meshed",
        dict(_NO_TIME),
    ),
    GalleryCase(
        "statistics.duration_curve.multi_network",
        "statistics",
        "duration_curve",
        "comparison",
        # a whole balance sums to zero per network, so follow one carrier instead
        {
            "metric": "energy_balance",
            "groupby": ["bus_carrier"],
            "filters": {"carrier": "wind"},
            "groupby_time": "none",
        },
    ),
    GalleryCase(
        "statistics.duration_curve.marks",
        "statistics",
        "duration_curve",
        "ac_dc_meshed",
        {
            "metric": "prices",
            "groupby": ["bus_carrier"],
            "filters": {"bus_carrier": "AC"},
            "step": "snapshot",
        },
        extras={"marks": {"mean": True, "above": [100], "below": [10]}},
    ),
    GalleryCase(
        "statistics.bar.emissions",
        "statistics",
        "bar",
        "ac_dc_meshed",
        {"metric": "emissions", "groupby": ["carrier"]},
    ),
    GalleryCase(
        "statistics.heatmap",
        "statistics",
        "heatmap",
        "ac_dc_meshed",
        {**_BALANCE, "step": "D"},
    ),
    # the compare source, every form
    GalleryCase("compare.stacked", "compare", "stacked", "scenarios", {}),
    GalleryCase("compare.stacked.pathway", "compare", "stacked", "pathway", {}),
    GalleryCase(
        "compare.delta",
        "compare",
        "delta",
        "scenarios",
        {"relative": "change"},
    ),
    GalleryCase(
        "compare.delta.bridge",
        "compare",
        "delta",
        "comparison",
        {"metric": "system_cost", "by": "carrier", "relative": "change"},
    ),
    GalleryCase(
        "compare.dots",
        "compare",
        "dots",
        "scenarios",
        {"metric": "capacity_factor", "by": "carrier"},
    ),
    GalleryCase(
        "compare.lines",
        "compare",
        "lines",
        # prices weight by dispatch, which the sector members leave degenerate
        "comparison",
        {"metric": "prices", "bus_carrier": "AC"},
    ),
    GalleryCase("compare.scorecard", "compare", "scorecard", "scenarios", {}),
    # the attribute source, every form
    GalleryCase(
        "attribute.bar",
        "attribute",
        "bar",
        "ac_dc_meshed",
        {"component": "Link", "attribute": "p_nom"},
    ),
    GalleryCase(
        "attribute.line",
        "attribute",
        "line",
        "ac_dc_meshed",
        {"component": "Link", "attribute": "p0"},
    ),
    GalleryCase(
        "attribute.heatmap",
        "attribute",
        "heatmap",
        "ac_dc_meshed",
        {"component": "Link", "attribute": "p0", "step": "D"},
    ),
    # the specials
    GalleryCase("sankey.sankey", "sankey", "sankey", "storage_hvdc", {}),
    # electrolysis and the turbine loop through the same bus carrier
    GalleryCase("sankey.sankey.loop", "sankey", "sankey", "model_energy", {}),
    GalleryCase(
        "cost_treemap.cost_treemap", "cost_treemap", "cost_treemap", "storage_hvdc", {}
    ),
    GalleryCase(
        "capacity_map.capacity_map", "capacity_map", "capacity_map", "ac_dc_meshed", {}
    ),
    GalleryCase(
        "capacity_map.capacity_map.americas",
        "capacity_map",
        "capacity_map",
        "ac_dc_meshed_americas",
        {},
    ),
    GalleryCase(
        "capacity_map.capacity_map.scigrid",
        "capacity_map",
        "capacity_map",
        "scigrid_de",
        {},
    ),
    GalleryCase(
        "conversion_graph.conversion_graph",
        "conversion_graph",
        "conversion_graph",
        "model_energy",
        {},
    ),
    GalleryCase(
        "conversion_graph.conversion_graph.sectors",
        "conversion_graph",
        "conversion_graph",
        "sector_coupled",
        {},
    ),
    # the file-bound sources, over the committed gallery inputs
    GalleryCase(
        "grid.cells",
        "grid",
        "cells",
        None,
        {
            "variable": "wind",
            "reduce": {"time": "first"},
            "credit": "Synthetic data",
        },
        files=("cells.nc",),
    ),
    GalleryCase(
        "grid.cells.tif",
        "grid",
        "cells",
        None,
        {"credit": "Synthetic data"},
        files=("cells.tif",),
    ),
    GalleryCase(
        "grid.cells.classes",
        "grid",
        "cells",
        None,
        {
            "classes": [
                {"label": "Urban", "codes": [12], "color": "#d62728"},
                {"label": "Cropland", "codes": [21, 31]},
                {"label": "Forest", "codes": [41], "color": "#2ca02c"},
            ],
            "credit": "Synthetic data",
        },
        files=("cells.tif",),
    ),
    GalleryCase(
        "geometry.choropleth",
        "geometry",
        "choropleth",
        None,
        {
            "join": {
                "file": "plants.csv",
                "on": "region",
                "value": "mw",
                "aggregate": "sum",
            },
            "unit": "MW",
        },
        files=("regions.geojson", "plants.csv"),
    ),
    GalleryCase(
        "geometry.points",
        "geometry",
        "points",
        None,
        {"value": "mw", "category": "kind", "unit": "MW"},
        files=("points.geojson",),
    ),
    GalleryCase(
        "geometry.lines",
        "geometry",
        "lines",
        None,
        {"value": "capacity", "unit": "MW"},
        files=("lines.geojson",),
    ),
    GalleryCase(
        "table.bar",
        "table",
        "bar",
        None,
        {
            "x": "technology",
            "value": "cost",
            "unit": "EUR/kW",
            "filters": {"year": 2030, "scenario": "base"},
        },
        files=("costs.csv",),
    ),
    GalleryCase(
        "table.stacked_bar.facet",
        "table",
        "stacked_bar",
        None,
        {"x": "year", "series": "technology", "value": "cost", "unit": "EUR/kW"},
        "scenario",
        files=("costs.csv",),
    ),
    GalleryCase(
        "table.line",
        "table",
        "line",
        None,
        {
            "x": "year",
            "series": "technology",
            "value": "cost",
            "unit": "EUR/kW",
            "filters": {"scenario": "base"},
        },
        files=("costs.csv",),
    ),
    GalleryCase(
        "table.area",
        "table",
        "area",
        None,
        {
            "x": "year",
            "series": "technology",
            "value": "cost",
            "unit": "EUR/kW",
            "filters": {"scenario": "base"},
        },
        files=("costs.csv",),
    ),
    GalleryCase(
        "table.heatmap",
        "table",
        "heatmap",
        None,
        {
            "x": "year",
            "series": "technology",
            "value": "cost",
            "unit": "EUR/kW",
            "filters": {"scenario": "ambitious"},
        },
        files=("costs.csv",),
    ),
    GalleryCase("dispatch.storage", "dispatch", "storage", "storage_hvdc", {}),
    GalleryCase("dispatch.generator", "dispatch", "generator", "ac_dc_meshed", {}),
)


def gallery_params() -> list[ParameterSet]:
    """`GALLERY_CASES` as pytest params, each in its fixture's xdist group."""
    return [
        pytest.param(
            case,
            id=case.name,
            marks=[] if case.fixture is None else [group_of(case.fixture)],
        )
        for case in GALLERY_CASES
    ]
