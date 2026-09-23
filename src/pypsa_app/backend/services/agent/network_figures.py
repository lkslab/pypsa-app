"""Draw one of the app's standard network figures for a session.

The analyst names a network and a kind; the builder in `network_charts`
computes the payload off the record, the figure template lays it out and
the figure is stored like any attached chart (`figure_draw.draw_and_store`).
The result carries the figure reference and the builder's summary, the
numbers the analyst quotes. Solved-only kinds are refused on an unsolved
network before anything is built.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.services.agent.figure_draw import draw_and_store
from pypsa_app.backend.services.agent.figures import FIGURE_MEDIA
from pypsa_app.backend.services.agent.network_charts import (
    ChartDataError,
    ChartPayload,
    Quantity,
    capacity_bars_data,
    capacity_map_data,
    conversion_graph_data,
    cost_bars_data,
    cost_treemap_data,
    dispatch_data,
    energy_flows_data,
)
from pypsa_app.backend.services.agent.network_data import project_network
from pypsa_app.backend.services.record import has_results

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

# The figure template each network figure kind draws through.
TEMPLATE_KIND: dict[str, str] = {
    "conversion_graph": "conversion_graph",
    "capacity_bars": "grouped_bars",
    "capacity_map": "capacity_map",
    "energy_flows": "sankey",
    "dispatch": "energy_balance",
    "cost_treemap": "cost_treemap",
    "cost_bars": "cost_breakdown",
}
SOLVED_ONLY: frozenset[str] = frozenset(
    {"energy_flows", "dispatch", "cost_treemap", "cost_bars"}
)


def _build(  # noqa: PLR0911 one branch per kind
    kind: str,
    record_path: Path,
    *,
    label: str,
    bus_carrier: str | None,
    quantity: Quantity,
    resample: str | None,
) -> ChartPayload:
    if kind == "conversion_graph":
        return conversion_graph_data(record_path)
    if kind == "capacity_bars":
        return capacity_bars_data(record_path, bus_carrier, quantity)
    if kind == "capacity_map":
        return capacity_map_data(record_path, bus_carrier, quantity)
    if kind == "energy_flows":
        return energy_flows_data(record_path)
    if kind == "dispatch":
        return dispatch_data(record_path, bus_carrier, resample)
    if kind == "cost_treemap":
        return cost_treemap_data(record_path)
    if kind == "cost_bars":
        return cost_bars_data(record_path, label)
    msg = f"unknown network figure kind {kind!r}; one of {', '.join(TEMPLATE_KIND)}"
    raise ChartDataError(msg)


def draw_network_figure(  # noqa: PLR0913
    db: Session,
    project: Project,
    session_id: uuid.UUID,
    network_id: uuid.UUID,
    *,
    kind: str,
    name: str,
    caption: str,
    figure_id: str | None,
    bus_carrier: str | None,
    quantity: Quantity,
    resample: str | None,
    max_bytes: int,
) -> dict[str, Any]:
    """The stored figure's reference plus the builder's summary and notes."""
    network = project_network(db, project, network_id)
    record_path = Path(network.record_path)
    if kind in SOLVED_ONLY and not has_results(record_path):
        msg = f"the network is not solved, so {kind} cannot be drawn"
        raise ChartDataError(msg)
    payload = _build(
        kind,
        record_path,
        label=network.name or network.filename or "network",
        bus_carrier=bus_carrier,
        quantity=quantity,
        resample=resample,
    )
    stored_id = draw_and_store(
        project,
        session_id,
        kind=TEMPLATE_KIND[kind],
        data=payload.data,
        figure_id=figure_id,
        regions_file=None,
        max_bytes=max_bytes,
    )
    return {
        "figure_id": stored_id,
        "name": name,
        "caption": caption,
        "media_type": FIGURE_MEDIA[".json"],
        "kind": kind,
        "summary": payload.summary,
        "notes": payload.notes,
    }
