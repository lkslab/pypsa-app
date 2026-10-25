"""Rendering a chart definition: records from its networks (or the run's files
for an input source), through the cache."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.schemas.charts import (
    ChartLint,
    ChartNetwork,
    ChartRenderResponse,
)
from pypsa_app.backend.services.charts.cache import cached_file_spec, cached_spec
from pypsa_app.backend.services.charts.compilers.facets import MAX_PANELS
from pypsa_app.backend.services.charts.definition import (
    needs_networks,
    parse_definition,
    query_model,
)
from pypsa_app.backend.services.charts.directive import chart_directive
from pypsa_app.backend.services.charts.inputs.osm import OFFLINE_NOTE
from pypsa_app.backend.services.charts.registry import (
    input_files,
    render_definition,
    render_input,
)
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.charts.titles import default_title
from pypsa_app.backend.services.networks.store import network_name, optional_network

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.charts import (
        ChartDefinition,
        ChartRenderRequest,
        ChartSpec,
    )

__all__ = [
    "RenderedChart",
    "cache_dump",
    "chart_lint",
    "render_cached",
    "render_chart",
    "render_chart_response",
    "render_input_cached",
    "resolve_records",
]


@dataclass(frozen=True)
class RenderedChart:
    definition: ChartDefinition
    spec: ChartSpec
    networks: list[ChartNetwork]


def cache_dump(definition: ChartDefinition) -> dict[str, Any]:
    """The definition as the cache hashes it: the query in full, defaults included."""
    query = query_model(definition.source).model_validate(definition.query)
    return {
        "source": definition.source,
        "form": definition.form,
        "query": query.model_dump(mode="json"),
        "networks": list(definition.networks),
        "facet": definition.facet,
    }


def chart_lint(spec: ChartSpec, facet: str | None = None) -> ChartLint:
    """What `spec` draws, so the agent can check it before citing it.

    `facet` comes from the definition, the cached spec's encoding omits it.
    """
    series = spec.option.get("series", [])
    points = sum(len(s.get("data", [])) for s in series)
    enc = spec.encoding
    x = enc.x if enc else None
    split = enc.series if enc else None
    names = {s.get("name", f"#{i}") for i, s in enumerate(series)}
    notes = [*spec.notes, *spec.details]
    # faceted charts hold one grid per panel; a stacked sankey one title per panel
    grids, titles = spec.option.get("grid"), spec.option.get("title")
    panels = (
        len(grids)
        if isinstance(grids, list)
        else len(titles)
        if isinstance(titles, list)
        else 0
    ) or 1
    if facet is not None:
        notes.append(
            f"{panels} panels by {facet} (at most {MAX_PANELS}); "
            f"each panel: x={x}, series={split}"
        )
    return ChartLint(
        x=x,
        series=split,
        series_count=len(names),
        points=points,
        unit=spec.unit,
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
        raise ChartRenderError(msg)
    return paths, records


def _online(spec: ChartSpec) -> bool:
    return OFFLINE_NOTE not in spec.notes


def render_cached(
    definition: ChartDefinition, records: Sequence[Path], network_ids: Sequence[str]
) -> ChartSpec:
    """`render_definition` through the cache, keyed on `cache_dump(definition)`."""
    return cached_spec(
        cache_dump(definition),
        records,
        lambda: render_definition(definition, records, network_ids),
        # a map drawn while the tile server was down is served, not kept
        keep=_online,
    )


def render_input_cached(definition: ChartDefinition, workdir: Path) -> ChartSpec:
    """`render_input` through the cache, keyed on the files the source reads."""
    files = input_files(definition, workdir)
    return cached_file_spec(
        cache_dump(definition),
        files,
        lambda: render_input(definition, workdir),
        keep=_online,
    )


def render_chart(project: Project, definition: ChartDefinition) -> RenderedChart:
    """The definition's spec and its networks' current names.

    Names are read after the cache, so a rename never serves a stale one. An
    input definition reads the project's workdir instead and names no network.
    """
    if not needs_networks(definition.source, definition.form):
        spec = render_input_cached(definition, project_dir(project))
        return RenderedChart(definition=definition, spec=spec, networks=[])
    paths, records = resolve_records(project, definition)
    spec = render_cached(definition, records, paths)
    return RenderedChart(
        definition=definition,
        spec=spec,
        networks=[
            ChartNetwork(id=path, name=network_name(record, path))
            for path, record in zip(paths, records, strict=True)
        ],
    )


def render_chart_response(
    project: Project, body: ChartRenderRequest
) -> ChartRenderResponse:
    """The chart `body` asks for over the project's networks, with title and lint."""
    definition = parse_definition(
        body.source, body.form, body.query, body.networks, body.facet
    )
    rendered = render_chart(project, definition)
    return ChartRenderResponse(
        definition=rendered.definition,
        spec=rendered.spec,
        networks=rendered.networks,
        title=default_title(rendered.definition),
        directive=chart_directive(rendered.definition),
        lint=chart_lint(rendered.spec, rendered.definition.facet),
    )
