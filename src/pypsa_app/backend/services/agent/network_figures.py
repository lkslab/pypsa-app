"""Draw one of the app's standard network figures for a session.

The analyst names a network and a kind; the builder in `network_charts`
computes the payload off the record, the figure template lays it out and
the figure is stored like any attached chart (`figure_draw.draw_and_store`).
The result carries the figure reference and the builder's summary, the
numbers the analyst quotes. Solved-only kinds are refused on an unsolved
network before anything is built. `draw_network_comparison` does the same
for one chart over several networks (capacity or cost side by side), the
first the reference, each labelled by its name.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.kernel.record import read_stamp
from pypsa_app.backend.kernel.record_views import has_results
from pypsa_app.backend.services.agent.figure_draw import draw_and_store
from pypsa_app.backend.services.agent.network_charts import (
    ChartDataError,
    ChartPayload,
    Member,
    Quantity,
    capacity_bars_data,
    capacity_compare_data,
    capacity_map_data,
    conversion_graph_data,
    cost_bars_data,
    cost_compare_data,
    cost_treemap_data,
    dispatch_data,
    energy_flows_data,
)
from pypsa_app.backend.services.figures.bundles import figure_directive
from pypsa_app.backend.services.networks.store import require_network

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.kernel.record import ConversionStamp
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
# The optional parameters each kind reads; one it does not read is refused,
# never dropped, so a chart never contradicts the request it was drawn for.
READS: dict[str, frozenset[str]] = {
    "conversion_graph": frozenset(),
    "capacity_bars": frozenset({"bus_carrier", "quantity"}),
    "capacity_map": frozenset({"bus_carrier", "quantity"}),
    "energy_flows": frozenset({"bus_carrier"}),
    "dispatch": frozenset({"bus_carrier", "resample"}),
    "cost_treemap": frozenset(),
    "cost_bars": frozenset(),
}
# Who reads a refused parameter, so the refusal points at the kinds that do.
_READ_BY: dict[str, str] = {
    "bus_carrier": (
        "the capacity kinds and the dispatch read it, energy_flows scopes to it"
    ),
    "resample": "the dispatch does",
}
# The figure template each comparison kind draws through.
COMPARISON_TEMPLATE: dict[str, str] = {
    "capacity_compare": "grouped_bars",
    "cost_compare": "cost_breakdown",
}


def _refuse_unread(kind: str, reads: frozenset[str], **given: object) -> None:
    """Refuse a parameter `kind` does not read rather than drop it."""
    for parameter, value in given.items():
        if value is not None and parameter not in reads:
            msg = f"{kind} takes no {parameter}; {_READ_BY[parameter]}"
            raise ChartDataError(msg)


def _build(  # noqa: PLR0911 one branch per kind
    kind: str,
    record_path: Path,
    *,
    label: str,
    bus_carrier: str | None,
    quantity: Quantity,
    resample: str | None,
) -> ChartPayload:
    if kind not in READS:
        msg = f"unknown network figure kind {kind!r}; one of {', '.join(TEMPLATE_KIND)}"
        raise ChartDataError(msg)
    _refuse_unread(kind, READS[kind], bus_carrier=bus_carrier, resample=resample)
    if kind == "conversion_graph":
        return conversion_graph_data(record_path)
    if kind == "capacity_bars":
        return capacity_bars_data(record_path, bus_carrier, quantity)
    if kind == "capacity_map":
        return capacity_map_data(record_path, bus_carrier, quantity)
    if kind == "energy_flows":
        return energy_flows_data(record_path, bus_carrier)
    if kind == "dispatch":
        return dispatch_data(record_path, bus_carrier, resample)
    if kind == "cost_treemap":
        return cost_treemap_data(record_path)
    return cost_bars_data(record_path, label)


def draw_network_figure(  # noqa: PLR0913
    project: Project,
    session_id: uuid.UUID,
    path: str,
    *,
    kind: str,
    name: str,
    title: str,
    caption: str,
    figure_id: str | None,
    bus_carrier: str | None,
    quantity: Quantity,
    resample: str | None,
) -> dict[str, Any]:
    """The stored bundle's reference plus the builder's summary and notes."""
    record_path = require_network(project, path)
    if kind in SOLVED_ONLY and not has_results(record_path):
        msg = f"the network is not solved, so {kind} cannot be drawn"
        raise ChartDataError(msg)
    payload = _build(
        kind,
        record_path,
        label=network_label(path, read_stamp(record_path)),
        bus_carrier=bus_carrier,
        quantity=quantity,
        resample=resample,
    )
    stored_id, meta, drawn_notes = draw_and_store(
        project,
        session_id=session_id,
        kind=TEMPLATE_KIND[kind],
        data=payload.data,
        title=title,
        caption=caption,
        anchor=name,
        figure_id=figure_id,
        regions_file=None,
        networks=[path],
        kind_label=kind,
    )
    return {
        "figure_id": stored_id,
        "project_id": project.id,
        "title": meta.title,
        "directive": figure_directive(stored_id),
        "anchor": name,
        "caption": caption,
        "kind": kind,
        "summary": payload.summary,
        "notes": [*payload.notes, *drawn_notes],
    }


def network_label(path: str, stamp: ConversionStamp | None) -> str:
    """What a chart calls the network: its stamp name, else its record stem."""
    return (stamp.name if stamp else "") or PurePosixPath(path).stem


def comparison_labels(
    paths: list[str], stamps: list[ConversionStamp | None]
) -> list[str]:
    """One label per network, in order; a name two networks share gets each
    holder's path tagged on, so their series stay apart."""
    labels = [
        network_label(path, stamp) for path, stamp in zip(paths, stamps, strict=True)
    ]
    shared = {label for label in labels if labels.count(label) > 1}
    return [
        f"{label} ({path})" if label in shared else label
        for label, path in zip(labels, paths, strict=True)
    ]


def draw_network_comparison(  # noqa: PLR0913
    project: Project,
    session_id: uuid.UUID,
    paths: list[str],
    *,
    kind: str,
    name: str,
    title: str,
    caption: str,
    figure_id: str | None,
    bus_carrier: str | None,
    quantity: Quantity,
) -> dict[str, Any]:
    """The stored comparison's reference, the networks it lines up and the
    builder's summary. Every path must be a project network with a record."""
    if kind not in COMPARISON_TEMPLATE:
        msg = (
            f"unknown comparison kind {kind!r}; one of {', '.join(COMPARISON_TEMPLATE)}"
        )
        raise ChartDataError(msg)
    record_paths = [require_network(project, path) for path in paths]
    stamps = [read_stamp(record_path) for record_path in record_paths]
    labels = comparison_labels(paths, stamps)
    solved = [has_results(record_path) for record_path in record_paths]
    if kind == "cost_compare" and not all(solved):
        unsolved = [label for label, ok in zip(labels, solved, strict=True) if not ok]
        msg = (
            f"{', '.join(unsolved)} not solved, so the cost comparison cannot be drawn"
        )
        raise ChartDataError(msg)
    if kind == "cost_compare":
        _refuse_unread(kind, frozenset(), bus_carrier=bus_carrier)
    members: list[Member] = list(zip(record_paths, labels, strict=True))
    payload = (
        cost_compare_data(members)
        if kind == "cost_compare"
        else capacity_compare_data(members, bus_carrier, quantity)
    )
    stored_id, meta, drawn_notes = draw_and_store(
        project,
        session_id=session_id,
        kind=COMPARISON_TEMPLATE[kind],
        data=payload.data,
        title=title,
        caption=caption,
        anchor=name,
        figure_id=figure_id,
        regions_file=None,
        networks=paths,
        kind_label=kind,
    )
    return {
        "figure_id": stored_id,
        "project_id": project.id,
        "title": meta.title,
        "directive": figure_directive(stored_id),
        "anchor": name,
        "caption": caption,
        "kind": kind,
        "networks": [
            {"path": path, "label": label, "solved": ok}
            for path, label, ok in zip(paths, labels, solved, strict=True)
        ],
        "summary": payload.summary,
        "notes": [*payload.notes, *drawn_notes],
    }
