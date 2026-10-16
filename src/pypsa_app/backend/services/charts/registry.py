"""The source registry: listing and the one render entry point for a definition."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pydantic import BaseModel

from pypsa_app.backend.services.charts.definition import FORMS, query_model
from pypsa_app.backend.services.charts.sources import (
    attribute,
    capacity_map,
    conversion_graph,
    cost_treemap,
    sankey,
    statistics,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pypsa_app.backend.services.charts.definition import ChartDefinition, Source
    from pypsa_app.backend.services.charts.source import ChartSource
    from pypsa_app.backend.services.charts.spec import ChartSpec

_BUILTIN: tuple[ChartSource, ...] = (
    statistics.SOURCE,
    attribute.SOURCE,
    sankey.SOURCE,
    cost_treemap.SOURCE,
    capacity_map.SOURCE,
    conversion_graph.SOURCE,
)

SOURCES: dict[Source, ChartSource] = {source.name: source for source in _BUILTIN}


class ChartFormInfo(BaseModel):
    """One form of a source, as the listing endpoint describes it."""

    name: str
    description: str
    max_networks: int
    needs_time: bool
    facets: bool


class ChartSourceInfo(BaseModel):
    """A source with its forms and its query's JSON schema."""

    name: str
    description: str
    forms: list[ChartFormInfo]
    query_schema: dict[str, Any]


def source_infos() -> list[ChartSourceInfo]:
    """Every source, in registry order."""
    return [
        ChartSourceInfo(
            name=source.name,
            description=source.description,
            forms=[
                ChartFormInfo(
                    name=name,
                    description=rule.description,
                    max_networks=rule.max_networks,
                    needs_time=rule.needs_time,
                    facets=rule.facets,
                )
                for name, rule in FORMS[source.name].items()
            ],
            query_schema=source.query_model.model_json_schema(),
        )
        for source in SOURCES.values()
    ]


def render_definition(
    definition: ChartDefinition,
    records: Sequence[Path],
    network_ids: Sequence[str],
) -> ChartSpec:
    """Draw `definition` over `records`, aligned with `network_ids`."""
    query = query_model(definition.source).model_validate(definition.query)
    return SOURCES[definition.source].render(
        definition.form, query, records, network_ids, facet=definition.facet
    )
