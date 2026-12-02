"""The source registry: the one render entry point for a definition."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.services.charts.currency import letter_currency, letter_notes
from pypsa_app.backend.services.charts.inputs import geometry, grid, table
from pypsa_app.backend.services.charts.sources import (
    attribute,
    capacity_map,
    compare,
    conversion_graph,
    cost_treemap,
    dispatch,
    sankey,
    statistics,
)

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.charts import ChartDefinition, ChartPayload
    from pypsa_app.backend.services.charts.bind import Bound
    from pypsa_app.backend.services.charts.source import Binds, ChartSource

_BUILTIN: tuple[ChartSource[Any], ...] = (
    statistics.SOURCE,
    compare.SOURCE,
    attribute.SOURCE,
    dispatch.SOURCE,
    sankey.SOURCE,
    cost_treemap.SOURCE,
    capacity_map.SOURCE,
    conversion_graph.SOURCE,
    grid.SOURCE,
    geometry.SOURCE,
    table.SOURCE,
)

SOURCES: dict[str, ChartSource[Any]] = {source.name: source for source in _BUILTIN}


def binding_of(definition: ChartDefinition) -> Binds:
    """What the definition's source binds: network records or run files."""
    return SOURCES[definition.source].binds


def render_definition(definition: ChartDefinition, bound: Bound) -> ChartPayload:
    """Draw the validated `definition` over `bound`."""
    source = SOURCES[definition.source]
    payload = source.render(definition, bound)
    if source.binds != "records":
        return payload
    records = list(bound.locals.values())
    return payload.model_copy(
        update={
            "unit": letter_currency(payload.unit, records),
            "notes": letter_notes(payload.notes, records),
        }
    )
