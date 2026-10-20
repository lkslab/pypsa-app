"""The source registry: listing and the one render entry point for a definition."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.schemas.charts import ChartFormInfo, ChartSourceInfo
from pypsa_app.backend.services.charts.definition import FORMS, query_model
from pypsa_app.backend.services.charts.sources import (
    attribute,
    capacity_map,
    conversion_graph,
    cost_treemap,
    emissions,
    sankey,
    statistics,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pypsa_app.backend.schemas.charts import ChartDefinition, ChartSpec, Source
    from pypsa_app.backend.services.charts.source import ChartSource

_BUILTIN: tuple[ChartSource, ...] = (
    statistics.SOURCE,
    attribute.SOURCE,
    sankey.SOURCE,
    cost_treemap.SOURCE,
    capacity_map.SOURCE,
    conversion_graph.SOURCE,
    emissions.SOURCE,
)

SOURCES: dict[Source, ChartSource] = {source.name: source for source in _BUILTIN}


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
