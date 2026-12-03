"""Rendering a chart definition: records from its networks, through the cache,
flattened into the response with its title, directive and lint.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.schemas.charts import (
    ChartNetwork,
    ChartRenderResponse,
    ReferenceLine,
)
from pypsa_app.backend.schemas.directive import chart_directive
from pypsa_app.backend.services.charts.bind import bind, materialize, materialize_now
from pypsa_app.backend.services.charts.cache import cached_payload
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.registry import (
    lint_of,
    render_definition,
    title_of,
)
from pypsa_app.backend.services.networks.records import network_name

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.charts import ChartDefinition, ChartPayload
    from pypsa_app.backend.services.charts.bind import Bound

__all__ = [
    "cache_dump",
    "chart_response",
    "render_bound",
    "render_cached",
    "render_chart_request",
    "render_chart_response",
    "with_style_lines",
]


@dataclass(frozen=True)
class RenderedChart:
    definition: ChartDefinition
    payload: ChartPayload
    networks: list[ChartNetwork]


def cache_dump(definition: ChartDefinition) -> dict[str, Any]:
    """The definition as the cache hashes it, without `style` and `echarts`."""
    return definition.model_dump(mode="json", exclude={"style", "echarts"})


def with_style_lines(
    payload: ChartPayload, definition: ChartDefinition
) -> ChartPayload:
    """A copy of `payload` with the definition's `style.lines` as reference lines."""
    style = definition.style
    if style is None:
        return payload
    return payload.with_reference_lines(
        [
            ReferenceLine(
                value=line.value,
                orientation="horizontal" if line.axis == "y" else "vertical",
                label=line.label,
            )
            for line in style.lines
        ]
    )


def render_cached(definition: ChartDefinition, bound: Bound) -> ChartPayload:
    """`render_definition` over `bound` through the cache, keyed on `bound.version`."""
    payload = cached_payload(
        cache_dump(definition),
        bound.version,
        lambda: render_definition(definition, bound),
    )
    return with_style_lines(payload, definition)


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
    given = getattr(definition, "labels", None)
    if not given:
        return None
    labels = {PurePosixPath(k).as_posix(): v for k, v in given.items()}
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
        title=getattr(query, "title", None) or payload.title or title_of(definition),
        credit=getattr(query, "credit", None),
        directive=chart_directive(definition),
        lint=lint_of(definition, payload),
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
