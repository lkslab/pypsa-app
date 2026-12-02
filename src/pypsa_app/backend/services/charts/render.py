"""Rendering a chart definition: records from its networks, through the cache,
flattened into the response with its title, directive and lint.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.schemas.charts import (
    ChartLint,
    ChartNetwork,
    ChartRenderResponse,
    CompareChart,
    DispatchData,
    GeoData,
    GeometryData,
    GraphData,
    GridData,
    SankeyData,
    StatisticsChart,
    TableData,
    TreeData,
    TreeNode,
)
from pypsa_app.backend.schemas.directive import chart_directive
from pypsa_app.backend.services.charts.bind import bind, materialize, materialize_now
from pypsa_app.backend.services.charts.cache import cached_payload
from pypsa_app.backend.services.charts.definition import (
    compare_refusals,
    parse_definition,
)
from pypsa_app.backend.services.charts.limits import MAX_PANELS
from pypsa_app.backend.services.charts.registry import render_definition
from pypsa_app.backend.services.charts.titles import default_title
from pypsa_app.backend.services.networks.records import network_name

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.charts import ChartDefinition, ChartPayload
    from pypsa_app.backend.services.charts.bind import Bound

__all__ = [
    "cache_dump",
    "chart_lint",
    "chart_response",
    "render_bound",
    "render_cached",
    "render_chart_request",
    "render_chart_response",
]


@dataclass(frozen=True)
class RenderedChart:
    definition: ChartDefinition
    payload: ChartPayload
    networks: list[ChartNetwork]


def cache_dump(definition: ChartDefinition) -> dict[str, Any]:
    """The definition as the cache hashes it: the query in full, defaults included."""
    return definition.model_dump(mode="json")


def _leaves(node: TreeNode) -> int:
    if not node.children:
        return 1
    return sum(_leaves(child) for child in node.children)


def _distinct(table: TableData, column: str | None) -> int:
    """How many values `column` takes over the rows, 1 without the column."""
    if column is None:
        return 1
    at = table.columns.index(column)
    return len({row[at] for row in table.rows})


def _categories(data: GeometryData) -> int:
    """The distinct category values over the features, 1 without a category."""
    if data.category is None:
        return 1
    seen = {(f.get("properties") or {}).get(data.category) for f in data.features}
    return max(len(seen), 1)


def chart_lint(definition: ChartDefinition, payload: ChartPayload) -> ChartLint:
    """What `payload` draws, so the agent can check it before citing it.

    A table reads its encoding: `series_count` is the distinct series values,
    `points` the rows, `panels` the distinct values of the definition's facet.
    The other kinds count their items: nodes and links, leaves, nodes and
    edges, pies and slices.
    """
    data = payload.data
    x = series = facet = None
    panels = 1
    notes = list(payload.notes)
    if isinstance(data, TableData):
        x, series = data.encoding.x, data.encoding.series
        series_count, points = _distinct(data, series), len(data.rows)
        if isinstance(definition, CompareChart):
            refused = ", ".join(
                f"{form} ({why})" for form, why in compare_refusals(definition).items()
            )
            notes.append(
                f"compare: {len(definition.networks)} members, reference "
                f"{payload.reference}; forms this query cannot take: "
                f"{refused or 'none'}"
            )
        if (
            isinstance(definition, StatisticsChart | CompareChart)
            and definition.facet is not None
        ):
            facet = definition.facet
            panels = _distinct(data, facet)
            notes.append(
                f"{panels} panels by {facet} (at most {MAX_PANELS}); "
                f"each panel: x={x}, series={series}"
            )
    elif isinstance(data, GridData):
        series_count = 1
        points = sum(v is not None for row in data.values for v in row)
    elif isinstance(data, GeometryData):
        series_count, points = _categories(data), len(data.features)
    elif isinstance(data, SankeyData):
        series_count, points = len(data.nodes), len(data.links)
    elif isinstance(data, TreeData):
        series_count = points = _leaves(data.root)
    elif isinstance(data, GraphData):
        series_count, points = len(data.nodes), len(data.edges)
    elif isinstance(data, DispatchData):
        stacked = data.form == "storage" and data.layout == "stacked"
        names = ["power", "state of charge"] if data.form == "storage" else ["output"]
        series, series_count = ", ".join(names), len(names)
        points = len(data.snapshots)
        panels = 2 if stacked else 1
    else:
        assert isinstance(data, GeoData)  # noqa: S101 the union is exhausted
        series_count = len(data.pies)
        points = sum(len(pie.slices) for pie in data.pies)
    return ChartLint(
        x=x,
        series=series,
        series_count=series_count,
        points=points,
        unit=payload.unit,
        notes=notes,
        facet=facet,
        panels=panels,
    )


def render_cached(definition: ChartDefinition, bound: Bound) -> ChartPayload:
    """`render_definition` over `bound` through the cache, keyed on `bound.version`."""
    return cached_payload(
        cache_dump(definition),
        bound.version,
        lambda: render_definition(definition, bound),
    )


def render_bound(definition: ChartDefinition, bound: Bound) -> RenderedChart:
    """The definition's payload and its networks' current names.

    Names are read after the cache, so a rename never serves a stale one. A
    file-bound chart carries no networks.
    """
    payload = render_cached(definition, bound)
    networks = (
        [
            ChartNetwork(
                id=path,
                name=member_label(definition, path)
                or network_name(bound.locals[path], path),
            )
            for path in bound.paths
        ]
        if bound.binds == "records"
        else []
    )
    return RenderedChart(definition=definition, payload=payload, networks=networks)


def member_label(definition: ChartDefinition, path: str) -> str | None:
    """The name a compare definition's `labels` give the member at `path`, if any."""
    if not isinstance(definition, CompareChart) or not definition.labels:
        return None
    labels = {PurePosixPath(k).as_posix(): v for k, v in definition.labels.items()}
    return labels.get(path)


def chart_response(
    definition: ChartDefinition,
    payload: ChartPayload,
    networks: list[ChartNetwork],
) -> ChartRenderResponse:
    """`payload` flattened into the response, with the title, directive and lint
    of `definition`.
    """
    query = definition.query
    return ChartRenderResponse(
        definition=definition,
        data=payload.data,
        unit=payload.unit,
        notes=payload.notes,
        carriers=payload.carriers,
        reference=payload.reference,
        ordinal=payload.ordinal,
        networks=networks,
        title=getattr(query, "title", None)
        or payload.title
        or default_title(definition),
        credit=getattr(query, "credit", None),
        directive=chart_directive(definition),
        lint=chart_lint(definition, payload),
    )


def render_chart_response(
    db: Session, project: Project, definition: ChartDefinition
) -> ChartRenderResponse:
    """`definition` drawn over what it binds, with title and lint.

    Network charts only: a file-bound definition is a 422. The one
    validation point: the facet rules run here, whether the definition came through
    the route's body or the agent's tool arguments.
    """
    checked = parse_definition(definition)
    bound = materialize_now(project, bind(db, project, checked))
    rendered = render_bound(checked, bound)
    return chart_response(rendered.definition, rendered.payload, rendered.networks)


async def render_chart_request(
    db: Session, project: Project, definition: ChartDefinition
) -> ChartRenderResponse:
    """`definition` drawn off the event loop, fetching files through the door.

    A file the hub cannot serve raises the door's `FileStateError`.
    """
    checked = parse_definition(definition)
    bound = await asyncio.to_thread(bind, db, project, checked)
    bound = await materialize(db, project, bound)
    rendered = await asyncio.to_thread(render_bound, checked, bound)
    return chart_response(rendered.definition, rendered.payload, rendered.networks)
