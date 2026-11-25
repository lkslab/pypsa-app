"""Rendering a chart definition: records from its networks, through the cache,
flattened into the response with its title, directive and lint.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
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
    is_file_bound,
)
from pypsa_app.backend.schemas.directive import chart_directive
from pypsa_app.backend.services.charts.cache import (
    cached_file_payload,
    cached_payload,
)
from pypsa_app.backend.services.charts.definition import (
    bound_files,
    compare_refusals,
    parse_definition,
)
from pypsa_app.backend.services.charts.inputs.resolve import resolve_inputs
from pypsa_app.backend.services.charts.limits import MAX_PANELS
from pypsa_app.backend.services.charts.registry import render_definition
from pypsa_app.backend.services.charts.titles import default_title
from pypsa_app.backend.services.networks.records import network_name, optional_network

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.charts import ChartDefinition, ChartPayload
    from pypsa_app.backend.services.charts.inputs.resolve import InputFile

__all__ = [
    "cache_dump",
    "chart_lint",
    "chart_response",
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


def resolve_records(
    project: Project, definition: ChartDefinition
) -> tuple[list[str], list[Path]]:
    """The definition's canonical network paths and their record directories.

    404 naming the path when a network is no record in the project, 422 for the
    same record named twice.
    """
    if is_file_bound(definition):
        msg = "A file-bound chart draws input files, not networks"
        raise UnprocessableError(msg)
    paths = [PurePosixPath(p).as_posix() for p in definition.networks]
    records: list[Path] = []
    for path in paths:
        record = optional_network(project, path)
        if record is None:
            msg = f"Network {path} not found"
            raise NotFoundError(msg)
        records.append(record)
    if len(set(records)) != len(records):
        dup = next(
            path
            for path, record in zip(paths, records, strict=True)
            if records.count(record) > 1
        )
        msg = f"duplicate network {dup} in the chart's networks"
        raise UnprocessableError(msg)
    return paths, records


def render_cached(
    definition: ChartDefinition, records: Sequence[Path], network_ids: Sequence[str]
) -> ChartPayload:
    """`render_definition` through the cache, keyed on `cache_dump(definition)`."""
    return cached_payload(
        cache_dump(definition),
        records,
        lambda: render_definition(definition, records, network_ids),
    )


def render_chart(project: Project, definition: ChartDefinition) -> RenderedChart:
    """The definition's payload and its networks' current names.

    Names are read after the cache, so a rename never serves a stale one.
    """
    paths, records = resolve_records(project, definition)
    payload = render_cached(definition, records, paths)
    return RenderedChart(
        definition=definition,
        payload=payload,
        networks=[
            ChartNetwork(
                id=path,
                name=member_label(definition, path) or network_name(record, path),
            )
            for path, record in zip(paths, records, strict=True)
        ],
    )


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
    project: Project, definition: ChartDefinition
) -> ChartRenderResponse:
    """`definition` drawn over the project's networks, with title and lint.

    The one validation point: the facet rules run here, whether the definition
    came through the route's body or the agent's tool arguments.
    """
    checked = parse_definition(definition)
    rendered = render_chart(project, checked)
    return chart_response(rendered.definition, rendered.payload, rendered.networks)


def _render_files(
    definition: ChartDefinition, files: Sequence[InputFile]
) -> ChartRenderResponse:
    payload = cached_file_payload(
        cache_dump(definition),
        files,
        lambda: render_definition(
            definition, [f.local for f in files], [f.path for f in files]
        ),
    )
    return chart_response(definition, payload, [])


async def render_chart_request(
    db: Session, project: Project, definition: ChartDefinition
) -> ChartRenderResponse:
    """`render_chart_response` for either kind of definition, off the event loop.

    A file-bound definition resolves its files through the door first, so a file the
    hub cannot serve raises the door's `FileStateError`.
    """
    checked = parse_definition(definition)
    if not is_file_bound(checked):
        return await asyncio.to_thread(render_chart_response, project, checked)
    files = await resolve_inputs(db, project, bound_files(checked))
    return await asyncio.to_thread(_render_files, checked, files)
