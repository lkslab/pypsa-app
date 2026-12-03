"""The source registry: the one render entry point for a definition."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.services.charts.currency import letter_currency, letter_notes
from pypsa_app.backend.services.charts.inputs import geometry, grid, table
from pypsa_app.backend.services.charts.notes import plain_notes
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
    from pypsa_app.backend.schemas.charts import (
        ChartDefinition,
        ChartLint,
        ChartPayload,
    )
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


def title_of(definition: ChartDefinition) -> str:
    """The default title of `definition`, as its source words it."""
    return SOURCES[definition.source].title(definition)


def check_definition(definition: ChartDefinition) -> None:
    """Refuse what `definition`'s source cannot draw, else return."""
    SOURCES[definition.source].check(definition)


def lint_of(definition: ChartDefinition, payload: ChartPayload) -> ChartLint:
    """What `payload` draws, as the source of `definition` counts it, its notes
    with carrier tokens as raw ids, since the agent reads them unlabelled.
    """
    lint = SOURCES[definition.source].lint(definition, payload)
    return lint.model_copy(update={"notes": plain_notes(lint.notes)})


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
