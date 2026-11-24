"""The scorecard of a comparison: eight fixed indicators down, the members across."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pandas as pd

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import ChartPayload, Encoding
from pypsa_app.backend.services.charts.currency import letter_currency
from pypsa_app.backend.services.charts.encoding import VALUE, table_data
from pypsa_app.backend.services.charts.quantity import scale_for
from pypsa_app.backend.services.charts.sectors import sector_of
from pypsa_app.backend.services.charts.sources.compare_measure import (
    Measured,
    Member,
    measure,
    require_same_unit,
)
from recordstats import open_record

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

__all__ = ["INDICATORS", "renewable_carriers", "scorecard"]

NONE_LEFT: Final = "no indicator measures two or more members"
_DISPATCH: Final = ("Generator", "Link")
_STORAGE: Final = ("Store", "StorageUnit")

# (id, label, better), `better` being the good side or `none`.
INDICATORS: Final[tuple[tuple[str, str, str], ...]] = (
    ("system_cost", "System cost", "lower"),
    ("net_co2", "Net CO₂", "lower"),
    ("electricity_price", "Mean electricity price", "lower"),
    ("renewable_share", "Renewable share of electricity", "higher"),
    ("new_generation_capacity", "New generation capacity", "none"),
    ("storage_energy_capacity", "Storage energy capacity", "none"),
    ("hydrogen_production", "Hydrogen production", "none"),
    ("curtailment", "Curtailment", "lower"),
)


def renewable_carriers(record: Path, emission_factors: dict[str, float]) -> set[str]:
    """Generator carriers with no emission factor and a time-varying `p_max_pu`."""
    with open_record(record) as reader:
        generators = reader.static("Generator", ["carrier"])
        names = reader.varying_members("Generator", "p_max_pu")
    return {
        str(carrier)
        for name, carrier in zip(generators["name"], generators["carrier"], strict=True)
        if str(name) in names and str(carrier) not in emission_factors
    }


class _Reading:
    """One member's indicator: a number and its unit, or None when unmeasured."""

    def __init__(self, value: float | None, unit: str | None = None) -> None:
        self.value = value
        self.unit = unit


def _total(measured: Measured, *, empty: float | None = None) -> _Reading:
    if measured.rows.empty:
        return _Reading(empty, measured.unit)
    return _Reading(float(measured.rows[VALUE].sum()), measured.unit)


def _electricity(member: Member) -> str | None:
    return member.profile.electricity


def _price(member: Member) -> _Reading:
    bus = _electricity(member)
    if bus is None:
        return _Reading(None)
    measured = measure(member, "prices", bus_carrier=bus)
    return _total(measured)


def _produced(member: Member, bus_carrier: str | list[str]) -> Measured:
    """Supply on `bus_carrier` without the transport carriers.

    A carrier that also withdraws at the same bus carrier (a DC link between AC
    buses, an H2 pipeline) only moves energy through, so it is no production.
    Storage built as one bidirectional link on a single carrier (AC bus to
    battery bus) is dropped the same way.
    """
    kept = [c for c in _DISPATCH if c in member.profile.components]
    measured = measure(member, "supply", bus_carrier=bus_carrier, components=kept)
    supply = measured.rows
    withdrawn = measure(
        member, "withdrawal", bus_carrier=bus_carrier, components=kept
    ).rows
    transport = set(zip(withdrawn["carrier"], withdrawn["bus_carrier"], strict=True))
    through = pd.Series(
        [
            key in transport
            for key in zip(supply["carrier"], supply["bus_carrier"], strict=True)
        ],
        index=supply.index,
        dtype=bool,
    )
    measured.rows = supply[~through].reset_index(drop=True)
    return measured


def _renewable_share(member: Member) -> _Reading:
    if "Generator" not in member.profile.components:
        return _Reading(None)
    bus = _electricity(member)
    if bus is None:
        return _Reading(None)
    rows = _produced(member, bus).rows
    total = rows[VALUE].sum()
    if rows.empty or total <= 0:
        return _Reading(None)
    green = renewable_carriers(member.record, member.profile.emission_factors)
    share = rows.loc[rows["carrier"].isin(green), VALUE].sum() / total * 100
    return _Reading(float(share), "%")


def _new_capacity(member: Member) -> _Reading:
    if "Generator" not in member.profile.components:
        return _Reading(None)
    measured = measure(member, "expanded_capacity", components=["Generator"])
    return _total(measured, empty=0.0)


def _storage(member: Member) -> _Reading:
    held = [c for c in _STORAGE if c in member.profile.components]
    if not held:
        return _Reading(None)
    measured = measure(member, "optimal_capacity", storage=True, components=held)
    measured.rows = measured.rows[measured.rows["sector"] != "Carbon"]
    return _total(measured, empty=0.0)


def _hydrogen(member: Member) -> _Reading:
    buses = [
        b.name for b in member.profile.bus_carriers if sector_of(b.name) == "Hydrogen"
    ]
    if not buses:
        return _Reading(None)
    return _total(_produced(member, buses), empty=0.0)


def _curtailment(member: Member) -> _Reading:
    if "Generator" not in member.profile.components:
        return _Reading(None)
    return _total(measure(member, "curtailment"), empty=0.0)


_READERS: Final[dict[str, Callable[[Member], _Reading]]] = {
    "system_cost": lambda m: _total(measure(m, "system_cost")),
    "net_co2": lambda m: _total(measure(m, "emissions"), empty=0.0),
    "electricity_price": _price,
    "renewable_share": _renewable_share,
    "new_generation_capacity": _new_capacity,
    "storage_energy_capacity": _storage,
    "hydrogen_production": _hydrogen,
    "curtailment": _curtailment,
}


def scorecard(members: Sequence[Member], reference: str) -> ChartPayload:
    """The indicators as a tidy table, `change` in percent against `reference`."""
    records = {m.id: m.record for m in members}
    rows: list[dict[str, object]] = []
    notes: list[str] = []
    for key, label, better in INDICATORS:
        readings = {m.id: _READERS[key](m) for m in members}
        measured = {k: r for k, r in readings.items() if r.value is not None}
        if len(measured) < 2:  # noqa: PLR2004 a comparison needs two members
            notes.append(f"{label} dropped: measured on fewer than two members")
            continue
        require_same_unit({k: r.unit for k, r in measured.items()}, records)
        rows.extend(_rows(label, better, measured, reference, records))
    if not rows:
        raise UnprocessableError(NONE_LEFT)
    frame = pd.DataFrame(
        rows, columns=["indicator", "network", VALUE, "unit", "change", "better"]
    )
    enc = Encoding(x="network", series="indicator")
    return ChartPayload(data=table_data(frame, enc), unit=None, notes=notes)


def _rows(
    label: str,
    better: str,
    measured: dict[str, _Reading],
    reference: str,
    records: dict[str, Path],
) -> list[dict[str, object]]:
    values = {k: float(r.value) for k, r in measured.items() if r.value is not None}
    unit = letter_currency(
        next(iter(measured.values())).unit, [records[k] for k in values]
    )
    divisor, shown = scale_for(max(abs(v) for v in values.values()), unit)
    base = values.get(reference)
    out = []
    for member, value in values.items():
        change = (
            None
            if member == reference or base is None or base == 0
            else (value - base) / abs(base) * 100
        )
        out.append(
            {
                "indicator": label,
                "network": member,
                VALUE: value / divisor,
                "unit": shown,
                "change": change,
                "better": better,
            }
        )
    return out
