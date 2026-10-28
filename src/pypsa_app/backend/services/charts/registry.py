"""The source registry: listing and the one render entry point for a definition."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.schemas.charts import ChartFormInfo, ChartSourceInfo
from pypsa_app.backend.services.charts.definition import FORMS, query_model
from pypsa_app.backend.services.charts.inputs import (
    emission_history,
    energy_balance,
    industry_heat,
    plant_fleet,
    resource_map,
    technology_assumptions,
)
from pypsa_app.backend.services.charts.sources import (
    attribute,
    capacity_map,
    compare,
    conversion_graph,
    conversion_sankey,
    cost_treemap,
    dispatch,
    emissions,
    price_map,
    sankey,
    statistics,
    technology_costs,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pypsa_app.backend.schemas.charts import ChartDefinition, ChartSpec, Source
    from pypsa_app.backend.services.charts.source import ChartSource, InputSource

_BUILTIN: tuple[ChartSource, ...] = (
    statistics.SOURCE,
    attribute.SOURCE,
    sankey.SOURCE,
    cost_treemap.SOURCE,
    capacity_map.SOURCE,
    conversion_graph.SOURCE,
    conversion_sankey.SOURCE,
    dispatch.SOURCE,
    emissions.SOURCE,
    price_map.SOURCE,
    compare.SOURCE,
    technology_costs.SOURCE,
)

SOURCES: dict[Source, ChartSource] = {source.name: source for source in _BUILTIN}

# Input sources read a run's files (`inputs/`) where `SOURCES` read its
# networks (`sources/`); both are listed and rendered through here.
INPUTS: dict[Source, InputSource] = {
    source.name: source
    for source in (
        resource_map.SOURCE,
        plant_fleet.SOURCE,
        emission_history.SOURCE,
        energy_balance.SOURCE,
        industry_heat.SOURCE,
        technology_assumptions.SOURCE,
    )
}


def source_infos() -> list[ChartSourceInfo]:
    """Every source, in registry order: the network sources, then the inputs."""
    listed: list[ChartSource | InputSource] = [*SOURCES.values(), *INPUTS.values()]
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
                    needs_networks=rule.needs_networks,
                )
                for name, rule in FORMS[source.name].items()
            ],
            query_schema=source.query_model.model_json_schema(),
        )
        for source in listed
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


def input_files(definition: ChartDefinition, workdir: Path) -> list[Path]:
    """The files an input definition reads under `workdir`, each existing."""
    query = query_model(definition.source).model_validate(definition.query)
    return INPUTS[definition.source].files(query, workdir)


def render_input(definition: ChartDefinition, workdir: Path) -> ChartSpec:
    """Draw an input definition from the run's files under `workdir`."""
    query = query_model(definition.source).model_validate(definition.query)
    return INPUTS[definition.source].render(definition.form, query, workdir)
