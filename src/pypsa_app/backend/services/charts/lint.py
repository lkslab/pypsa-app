"""What a payload draws, one helper per data kind, for the sources' `lint` hooks."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.schemas.charts import (
    ChartLint,
    GeoData,
    GeometryData,
    GraphData,
    GridData,
    SankeyData,
    TableData,
    TreeData,
)
from pypsa_app.backend.services.charts.limits import MAX_PANELS

if TYPE_CHECKING:
    from collections.abc import Sequence

    from pypsa_app.backend.schemas.charts import ChartPayload, TreeNode

__all__ = [
    "geo_lint",
    "geometry_lint",
    "graph_lint",
    "grid_lint",
    "sankey_lint",
    "table_lint",
    "tree_lint",
]


def _lint(  # noqa: PLR0913 the fields of a lint
    payload: ChartPayload,
    *,
    series_count: int,
    points: int,
    notes: Sequence[str] = (),
    x: str | None = None,
    series: str | None = None,
    facet: str | None = None,
    panels: int = 1,
) -> ChartLint:
    return ChartLint(
        x=x,
        series=series,
        series_count=series_count,
        points=points,
        unit=payload.unit,
        notes=[*payload.notes, *notes],
        facet=facet,
        panels=panels,
    )


def _distinct(table: TableData, column: str | None) -> int:
    """How many values `column` takes over the rows, 1 without the column."""
    if column is None:
        return 1
    at = table.columns.index(column)
    return len({row[at] for row in table.rows})


def table_lint(
    payload: ChartPayload, facet: str | None = None, notes: Sequence[str] = ()
) -> ChartLint:
    """A table's encoding counted as series, rows and panels."""
    data = payload.data
    assert isinstance(data, TableData)  # noqa: S101 the source's kind
    enc = data.encoding
    panels = 1
    extra = list(notes)
    if facet is not None:
        panels = _distinct(data, facet)
        extra.append(
            f"{panels} panels by {facet} (at most {MAX_PANELS}); "
            f"each panel: x={enc.x}, series={enc.series}"
        )
    elif enc.layout == "stacked" and any(
        spec.axis == "secondary" for spec in enc.series_specs.values()
    ):
        panels = 2
    return _lint(
        payload,
        series_count=_distinct(data, enc.series),
        points=len(data.rows),
        notes=extra,
        x=enc.x,
        series=enc.series,
        facet=facet,
        panels=panels,
    )


def sankey_lint(payload: ChartPayload) -> ChartLint:
    """Nodes as series, links as points."""
    data = payload.data
    assert isinstance(data, SankeyData)  # noqa: S101 the source's kind
    return _lint(payload, series_count=len(data.nodes), points=len(data.links))


def _leaves(node: TreeNode) -> int:
    if not node.children:
        return 1
    return sum(_leaves(child) for child in node.children)


def tree_lint(payload: ChartPayload) -> ChartLint:
    """The leaves, as both series and points."""
    data = payload.data
    assert isinstance(data, TreeData)  # noqa: S101 the source's kind
    leaves = _leaves(data.root)
    return _lint(payload, series_count=leaves, points=leaves)


def graph_lint(payload: ChartPayload) -> ChartLint:
    """Nodes as series, edges as points."""
    data = payload.data
    assert isinstance(data, GraphData)  # noqa: S101 the source's kind
    return _lint(payload, series_count=len(data.nodes), points=len(data.edges))


def geo_lint(payload: ChartPayload) -> ChartLint:
    """Pies as series, slices as points."""
    data = payload.data
    assert isinstance(data, GeoData)  # noqa: S101 the source's kind
    return _lint(
        payload,
        series_count=len(data.pies),
        points=sum(len(pie.slices) for pie in data.pies),
    )


def grid_lint(payload: ChartPayload) -> ChartLint:
    """One series, the filled cells as points."""
    data = payload.data
    assert isinstance(data, GridData)  # noqa: S101 the source's kind
    return _lint(
        payload,
        series_count=1,
        points=sum(v is not None for row in data.values for v in row),
    )


def geometry_lint(payload: ChartPayload) -> ChartLint:
    """The distinct categories as series, the features as points."""
    data = payload.data
    assert isinstance(data, GeometryData)  # noqa: S101 the source's kind
    if data.category is None:
        categories = 1
    else:
        seen = {(f.get("properties") or {}).get(data.category) for f in data.features}
        categories = max(len(seen), 1)
    return _lint(payload, series_count=categories, points=len(data.features))
