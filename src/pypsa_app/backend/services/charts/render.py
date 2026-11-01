"""Rendering a chart definition: records from its networks, through the cache,
flattened into the response with its title, directive and lint.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.schemas.charts import (
    ChartLint,
    ChartNetwork,
    ChartRenderResponse,
    GeoData,
    GraphData,
    SankeyData,
    StatisticsChart,
    TableData,
    TreeData,
    TreeNode,
)
from pypsa_app.backend.services.charts.cache import cached_payload
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.directive import chart_directive
from pypsa_app.backend.services.charts.limits import MAX_PANELS
from pypsa_app.backend.services.charts.registry import render_definition
from pypsa_app.backend.services.charts.titles import default_title
from pypsa_app.backend.services.networks.records import network_name, optional_network

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.charts import ChartDefinition, ChartPayload

__all__ = [
    "cache_dump",
    "chart_lint",
    "chart_response",
    "render_cached",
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
        if isinstance(definition, StatisticsChart) and definition.facet is not None:
            facet = definition.facet
            panels = _distinct(data, facet)
            notes.append(
                f"{panels} panels by {facet} (at most {MAX_PANELS}); "
                f"each panel: x={x}, series={series}"
            )
    elif isinstance(data, SankeyData):
        series_count, points = len(data.nodes), len(data.links)
    elif isinstance(data, TreeData):
        series_count = points = _leaves(data.root)
    elif isinstance(data, GraphData):
        series_count, points = len(data.nodes), len(data.edges)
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
            ChartNetwork(id=path, name=network_name(record, path))
            for path, record in zip(paths, records, strict=True)
        ],
    )


def chart_response(
    definition: ChartDefinition,
    payload: ChartPayload,
    networks: list[ChartNetwork],
) -> ChartRenderResponse:
    """`payload` flattened into the response, with the title, directive and lint
    of `definition`.
    """
    return ChartRenderResponse(
        definition=definition,
        data=payload.data,
        unit=payload.unit,
        notes=payload.notes,
        carriers=payload.carriers,
        networks=networks,
        title=default_title(definition),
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
