"""The source registry: the one render entry point for a definition."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.schemas.charts import is_file_bound
from pypsa_app.backend.services.charts.currency import letter_currency, letter_notes
from pypsa_app.backend.services.charts.sources import (
    attribute,
    capacity_map,
    compare,
    conversion_graph,
    cost_treemap,
    dispatch,
    geometry,
    grid,
    sankey,
    statistics,
    table,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pypsa_app.backend.schemas.charts import ChartDefinition, ChartPayload
    from pypsa_app.backend.services.charts.source import ChartSource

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


def render_definition(
    definition: ChartDefinition,
    records: Sequence[Path],
    network_ids: Sequence[str],
) -> ChartPayload:
    """Draw the validated `definition` over `records`, aligned with `network_ids`."""
    payload = SOURCES[definition.source].render(definition, records, network_ids)
    if is_file_bound(definition):
        return payload
    return payload.model_copy(
        update={
            "unit": letter_currency(payload.unit, records),
            "notes": letter_notes(payload.notes, records),
        }
    )
