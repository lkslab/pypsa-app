"""Statistics over the project's networks for the agent's network analyst.

The analyst reads a network by id through the app, never through the
sandbox: the record is built into a pypsa network in-process and its
`n.statistics` answer per spec, the same door the public statistics route
uses, minus the Prefect task. Caps keep an answer within what a model can
carry; a spec past them is refused per key with what to change.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.schemas.statistics import MAX_AGENT_STATISTICS_NETWORKS
from pypsa_app.backend.services.networks.load import NetworkService
from pypsa_app.backend.services.networks.statistics import (
    BatchSpec,
    get_statistics_batch,
)
from pypsa_app.backend.services.networks.store import require_network

if TYPE_CHECKING:
    import pypsa

    from pypsa_app.backend.models import Project

# A serialized frame past these is more than a turn can carry: the analyst
# is told to resample or group coarser instead.
MAX_STATISTIC_COLUMNS = 4000
MAX_STATISTIC_ROWS = 400


_SECTOR_EXACT: dict[str, str] = {
    "ac": "Power",
    "dc": "Power",
    "low voltage": "Power",
    "electricity": "Power",
}
_SECTOR_RULES: list[tuple[tuple[str, ...], str]] = [
    # the steel and cement routes' emission buses are CO2 in tonnes
    (("co2", "process emissions", "emission"), "Carbon"),
    (("h2", "hydrogen"), "Hydrogen"),
    # industrial process heat goes before the Heat rule: the fork's temperature
    # band buses, low-temperature heat for industry and the cement kiln's heat
    # bus are industry demand, not the buildings heat sector
    (("heat100-200 industry", "heat200-500 industry", "heat500+ industry"), "Industry"),
    (("heat for industry", "cement heat"), "Industry"),
    (("heat", "water tank", "water pits"), "Heat"),
    (
        ("ev", "li ion", "land transport", "shipping", "aviation", "kerosene"),
        "Transport",
    ),
    (
        (
            "industry",
            "steel",
            "hbi",
            "dri",
            "cement",
            "clinker",
            "hvc",
            "ammonia",
            "naphtha",
            "methanol",
        ),
        "Industry",
    ),
    (
        (
            "gas",
            "lng",
            "oil",
            "biomass",
            "coal",
            "lignite",
            "uranium",
            "solid",
            "waste",
        ),
        "Fuels",
    ),
    (("battery",), "Power"),
]


def sector_of(bus_carrier: str) -> str | None:
    """The sector a bus carrier belongs to by its name, None when unsure."""
    name = bus_carrier.lower().strip()
    if name in _SECTOR_EXACT:
        return _SECTOR_EXACT[name]
    for needles, sector in _SECTOR_RULES:
        if any(needle in name for needle in needles):
            return sector
    return None


def _too_large(frame: dict[str, Any]) -> str | None:
    columns = len(frame.get("columns") or [])
    rows = len(frame.get("index") or [])
    if columns > MAX_STATISTIC_COLUMNS:
        return (
            f"{columns} columns is more than the {MAX_STATISTIC_COLUMNS} an answer "
            "can carry; pass resample ('3h' or 'D') for a per-snapshot statistic"
        )
    if rows > MAX_STATISTIC_ROWS:
        return (
            f"{rows} rows is more than the {MAX_STATISTIC_ROWS} an answer can carry; "
            "group coarser (groupby='carrier') or narrow with bus_carrier"
        )
    return None


class StatisticSpecError(DomainError):
    """A spec asks for something its own parameters cannot support."""

    status_code = 422


# The uses a carrier on a bus carrier's buses can serve, besides the sectors
# `sector_of` names: the fuel's own transport and storage (pipelines, stores),
# a load with no sector of its own, and the generators feeding the bus.
USE_TRANSPORT = "Transport/storage"
USE_DEMAND = "Demand"
USE_SUPPLY = "Supply"
# Not a use of the fuel, so left out of `groups: "use_sector"`.
_NOT_A_USE = frozenset({USE_TRANSPORT, USE_SUPPLY})
USE_SECTOR = "use_sector"
# Rows a profile names by share; enough to see whether six lines would do.
PROFILE_TOP = 6
_PORT = re.compile(r"bus\d")


def _link_use(at_ports: list[str | None], bus_carrier: str) -> str:
    """What a link touching `bus_carrier` does with it, read off its ports.

    A link runs bus0 to bus1, the other ports carrying by-products and
    auxiliaries (a pipeline's compression electricity at bus2). The fuel
    coming out at bus1 is supply into the bus, or transport when it also went
    in at bus0; the fuel going in is used for whatever comes out at bus1,
    else at the other ports, else for a demand `sector_of` cannot place.
    """
    first, second, *rest = [*at_ports, None, None][:5]
    if second == bus_carrier:
        return USE_TRANSPORT if first == bus_carrier else USE_SUPPLY
    for carrier in (second, *rest):
        if carrier and carrier != bus_carrier and (sector := sector_of(carrier)):
            return sector
    return USE_DEMAND


def _link_uses(n: pypsa.Network, bus_carrier: str) -> dict[str, Counter[str]]:
    """Per link carrier, votes for the use its members make of `bus_carrier`."""
    bus_carriers = n.buses["carrier"].astype(str)
    ports = sorted(c for c in n.links.columns if _PORT.fullmatch(c))
    at_ports = n.links[ports].apply(lambda col: col.map(bus_carriers))
    touching = n.links.loc[(at_ports == bus_carrier).any(axis=1), "carrier"]
    votes: dict[str, Counter[str]] = defaultdict(Counter)
    for name, carrier in touching.items():
        carriers = [c if isinstance(c, str) and c else None for c in at_ports.loc[name]]
        votes[str(carrier)][_link_use(carriers, bus_carrier)] += 1
    return votes


def _use_sectors_of(n: pypsa.Network, bus_carrier: str) -> dict[str, str]:
    """The use each component carrier touching `bus_carrier` buses serves."""
    votes = _link_uses(n, bus_carrier)
    on_bus = n.buses.index[n.buses["carrier"].astype(str) == bus_carrier]
    for component, use in (
        (n.loads, None),
        (n.stores, USE_TRANSPORT),
        (n.storage_units, USE_TRANSPORT),
        (n.generators, USE_SUPPLY),
    ):
        members = component.loc[component["bus"].isin(on_bus), "carrier"]
        for carrier in members.astype(str):
            votes[carrier][use or sector_of(carrier) or USE_DEMAND] += 1
    return {carrier: count.most_common(1)[0][0] for carrier, count in votes.items()}


def use_sectors(record_paths: list[str], bus_carrier: str) -> dict[str, str]:
    """Per component carrier on `bus_carrier` buses, the use it serves.

    Read off each record's built network (cached, the same load the
    statistics take); the first record wins where networks disagree.
    """
    uses: dict[str, str] = {}
    for path in record_paths:
        n = NetworkService(path, use_cache=True).n
        for carrier, use in _use_sectors_of(n, bus_carrier).items():
            uses.setdefault(carrier, use)
    return uses


_HEX_COLOUR = re.compile(r"^#[0-9a-fA-F]{6}$")


def carrier_colours(record_paths: list[str], carriers: list[str]) -> dict[str, str]:
    """The model's own colour of each carrier, `#rrggbb` only, the reference
    network's first: what a chart of those carriers should paint them."""
    colours: dict[str, str] = {}
    wanted = set(carriers)
    for path in record_paths:
        table = NetworkService(path, use_cache=True).n.carriers
        for carrier, colour in table["color"].items():
            if carrier in wanted and carrier not in colours:
                value = str(colour).strip()
                if _HEX_COLOUR.match(value):
                    colours[str(carrier)] = value.lower()
    return colours


def _bus_carrier_of(spec: dict[str, Any]) -> str | None:
    value = (spec.get("parameters") or {}).get("bus_carrier")
    return value if isinstance(value, str) and value else None


def _resolve_groups(
    spec: dict[str, Any], record_paths: list[str]
) -> tuple[BatchSpec, list[str], dict[str, str]]:
    """The spec as the service takes it: `groups: "use_sector"` turned into
    the explicit mapping it sums by (the fuel's own transport, storage and
    supply dropped), with notes saying what went where. Returns the uses
    read for the profile's hint as well."""
    bus_carrier = _bus_carrier_of(spec)
    uses = use_sectors(record_paths, bus_carrier) if bus_carrier else {}
    groups = spec.get("groups")
    drop: list[str] | None = spec.get("drop")
    notes: list[str] = []
    if groups == USE_SECTOR:
        if bus_carrier is None:
            msg = (
                f"groups {USE_SECTOR!r} needs parameters.bus_carrier: the sector a "
                "carrier serves is read off the buses on its other side"
            )
            raise StatisticSpecError(msg)
        grouped: dict[str, list[str]] = defaultdict(list)
        for carrier, use in sorted(uses.items()):
            if use not in _NOT_A_USE:
                grouped[use].append(carrier)
        groups = dict(sorted(grouped.items()))
        notes.append(
            f"grouped by use of {bus_carrier}: "
            + "; ".join(f"{use}: {', '.join(cs)}" for use, cs in groups.items())
        )
        if left_out := sorted(c for c, use in uses.items() if use in _NOT_A_USE):
            drop = sorted({*(drop or []), *left_out})
            notes.append(
                "left out as the fuel's own transport, storage or supply: "
                f"{', '.join(left_out)}"
            )
    # Rows are keyed by carrier id, never display name: that is what `drop`,
    # `groups` and the use hint match on, and what a figure template wants.
    parameters = {"nice_names": False, **(spec.get("parameters") or {})}
    ready: BatchSpec = {
        "key": spec["key"],
        "statistic": spec["statistic"],
        "parameters": parameters,
        "resample": spec.get("resample"),
        "drop": drop,
        "groups": groups if isinstance(groups, dict) else None,
    }
    return ready, notes, uses


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _profile(
    frame: dict[str, Any], uses: dict[str, str], colours: dict[str, str]
) -> dict[str, Any]:
    """Facts about the answer a caller reads before deciding how to chart it:
    its size, which rows carry the total, which never move, the use each
    carrier serves where a bus carrier was queried, and the model's colour
    of each carrier (a group name has none: its colour is the caller's to
    choose)."""
    index = frame.get("index") or []
    data = frame.get("data") or []
    labels = [" / ".join(str(x) for x in row) for row in index]
    row_abs = [sum(abs(v) for v in row if _is_number(v)) for row in data]
    total = sum(row_abs)
    order = sorted(range(len(labels)), key=lambda i: -row_abs[i])[:PROFILE_TOP]
    top_rows = [
        {
            "label": labels[i],
            "share_pct": round(100 * row_abs[i] / total, 1) if total else 0.0,
        }
        for i in order
    ]
    flat_rows = [
        labels[i]
        for i, row in enumerate(data)
        if len(row) > 1 and len({v for v in row if v is not None}) <= 1
    ]
    max_abs = max((abs(v) for row in data for v in row if _is_number(v)), default=0.0)
    profile: dict[str, Any] = {
        "rows": len(index),
        "columns": len(frame.get("columns") or []),
        "total_abs": round(total, 3),
        "max_abs": round(max_abs, 3),
        "top_rows": top_rows,
        "flat_rows": flat_rows,
    }
    carriers = frame.get("carriers") or []
    if uses and carriers:
        profile["use_sector"] = {c: uses[c] for c in carriers if c in uses}
    if known := {c: colours[c] for c in carriers if c in colours}:
        profile["colours"] = known
    return profile


def agent_network_statistics(
    project: Project,
    paths: list[str],
    specs: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """`get_statistics_batch` over the project's networks, capped per key.

    Every path must name a network record of `project`; a foreign or unknown
    one is a 404 for the whole request, so nothing leaks about other
    projects. At most `MAX_AGENT_STATISTICS_NETWORKS` (the schema enforces it
    too). An answer is `{"ok": frame, "profile": {...}, "notes": [...]}`: the
    frame, facts about it (size, top rows by share, flat rows, the use each
    carrier serves, the model's colour of each carrier) and what
    `drop`/`groups` did to it; a refused key is `{"error": what to change}`.
    """
    if len(paths) > MAX_AGENT_STATISTICS_NETWORKS:
        msg = f"at most {MAX_AGENT_STATISTICS_NETWORKS} networks per call"
        raise DomainError(msg, status_code=422)
    record_paths = [str(require_network(project, path)) for path in paths]
    resolved: list[BatchSpec] = []
    prelude: dict[str, tuple[list[str], dict[str, str]]] = {}
    refused: dict[str, dict[str, Any]] = {}
    for spec in specs:
        try:
            ready, notes, uses = _resolve_groups(spec, record_paths)
        except DomainError as exc:
            refused[spec["key"]] = {"error": exc.detail}
            continue
        resolved.append(ready)
        prelude[spec["key"]] = (notes, uses)
    results = get_statistics_batch(record_paths, resolved) if resolved else {}
    answers: dict[str, dict[str, Any]] = dict(refused)
    for key, result in results.items():
        ok = result.get("ok")
        if not isinstance(ok, dict):
            answers[key] = result
            continue
        frame = {k: v for k, v in ok.items() if k != "notes"}
        problem = _too_large(frame)
        if problem:
            answers[key] = {"error": problem}
            continue
        notes, uses = prelude[key]
        colours = carrier_colours(record_paths, frame.get("carriers") or [])
        answers[key] = {
            "ok": frame,
            "profile": _profile(frame, uses, colours),
            "notes": [*notes, *(ok.get("notes") or [])],
        }
    return answers
