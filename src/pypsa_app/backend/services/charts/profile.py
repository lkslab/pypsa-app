"""The record profile: what a network is, read once per record for every chart.

A source reads the profile before it decides what to draw (solved or not, one
period or several, which bus carriers carry mass rather than energy, which
sector each belongs to, where the model books its emissions), so that
knowledge lives here and not in the agent.
The profile is built from one `record_sql` open and cached in-process by
`(path, record_state)`: the record version and its annotations' stamps.

The profile does not join the chart cache key: it is a pure function of the
record version and of the code in this module and `sectors.py`. The rule that
follows: any change to `profile.py` or `sectors.py` that changes a drawn chart
bumps `ENGINE_SALT` in `spec.py`, or cached renders from the old rules are
served.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Final, Literal

import pandas as pd
from pydantic import BaseModel

from pypsa_app.backend.kernel.record import read_annotation, record_state
from pypsa_app.backend.services.charts.sectors import (
    OTHER,
    SECTOR_OPTIONS,
    SECTORS,
    sector_of,
)
from pypsa_app.backend.services.charts.spec import ChartRenderError
from recordstats.views import RESULT_OUTPUTS, record_sql

if TYPE_CHECKING:
    from collections.abc import Mapping

    from recordstats.views import RecordSQL

# The annotation kind the decision model's sector per carrier is written as,
# and the format of its payload this module reads.
SECTORS_ANNOTATION: Final = "sectors"
SECTORS_FORMAT: Final = 1
# A classification under this confidence is listed as unsure.
UNSURE: Final = 0.5

# A bus unit in tonnes (`t`, `t_co2`, `Mt`): mass, not energy.
_TONNE_UNIT: Final = re.compile(r"[kMG]?t(?:$|[_\W])", re.IGNORECASE)
# What `mass_bus_carriers` reports for a carbon bus whose buses declare no unit.
MASS_BY_NAME: Final = "no unit, carbon by name"


def is_mass_unit(unit: str) -> bool:
    """Whether a bus unit reads as tonnes (`t`, `t_co2`, `Mt`), mass not energy."""
    return _TONNE_UNIT.match(unit.strip()) is not None


# Snapshots of the first period the step is inferred over.
_STEP_SAMPLE: Final = 1000
# Static frames whose `carrier` is a bus carrier or the carrier table itself.
_NOT_A_USER: Final = frozenset({"Bus", "Carrier"})
_STORAGE: Final = ("Store", "StorageUnit")
_PROFILES_KEPT: Final = 64
# The bus carrier sector-coupled models book emissions on, and the word in a
# bus name that marks it when the carrier is called something else.
_ATMOSPHERE: Final = "co2"
_ATMOSPHERE_IN_NAME: Final = "atmosphere"
# A CO2 cap at or over this many tonnes (a teratonne) is a placeholder, not a cap.
_UNBOUNDED: Final = 1e12


class BusCarrierProfile(BaseModel, frozen=True):
    """One bus carrier: its unit, whether it is mass, its sector and its users."""

    name: str
    unit: str | None
    mass: bool
    sector: str | None
    bus_count: int
    carriers: tuple[str, ...]
    load: float | None
    """The energy its buses' loads draw over the horizon in the bus unit
    (`p_set` weighted by the generators weighting), None without a load."""


class RecordProfile(BaseModel, frozen=True):
    """The network-level facts a chart source reads before drawing a record."""

    version: Literal[2] = 2
    solved: bool
    multi_period: bool
    stochastic: bool
    periods: tuple[int, ...]
    scenarios: tuple[str, ...]
    horizon: int | None
    snapshot_count: int
    snapshot_start: str | None
    snapshot_end: str | None
    snapshot_step: str | None
    weighted_hours: float | None
    bus_count: int
    countries: tuple[str, ...]
    components: dict[str, int]
    carriers: tuple[str, ...]
    storage_carriers: tuple[str, ...]
    generator_carriers: tuple[str, ...]
    bus_carriers: tuple[BusCarrierProfile, ...]
    sectors: tuple[str, ...]
    atmosphere: str | None
    """The mass bus carrier the model books emissions on (`co2` on pypsa-eur and
    pypsa-earth), None on a network without one."""
    emission_factors: dict[str, float]
    """`Carrier.co2_emissions` per carrier that sets one, the atmosphere's own
    carrier left out: what a generator's primary energy emits."""
    co2_limit: float | None
    """The tightest CO2 cap among the global constraints on `co2_emissions`
    (pypsa's primary-energy cap or pypsa-eur's atmosphere cap), in tonnes."""
    classified: bool
    """Whether the decision model's sector classification (the `sectors`
    annotation) was read; without it sectors come from the name rules."""
    carrier_sectors: dict[str, str]
    """The classified sector of every carrier the annotation names, bus and
    component carriers alike, `Other` included; `{}` without an annotation."""
    unsure: tuple[str, ...]
    """The carriers classified with a confidence under `UNSURE`, sorted."""

    @property
    def mass_bus_carriers(self) -> dict[str, str]:
        """The bus carriers in tonnes, with their unit, or with how they were
        recognised when their buses declare none (pypsa-earth leaves `Bus.unit`
        empty, so a `co2` bus is mass by its name alone).
        """
        return {b.name: b.unit or MASS_BY_NAME for b in self.bus_carriers if b.mass}

    @property
    def energy_only(self) -> bool:
        """Whether every bus carrier is energy, none mass."""
        return not any(b.mass for b in self.bus_carriers)

    def bus_sector(self, bus_carrier: str) -> str:
        """A bus carrier's sector: the profile's (classified or by name), the
        name rules for one the profile lacks, else `Other`."""
        for b in self.bus_carriers:
            if b.name == bus_carrier:
                return b.sector or OTHER
        return sector_of(bus_carrier) or OTHER

    def carrier_sector(self, carrier: str, bus_carrier: str | None = None) -> str:
        """A component carrier's sector: its classified sector, else the name
        rules on it, else the sector of the bus carrier it sits on, else `Other`.
        """
        classified = self.carrier_sectors.get(carrier)
        if classified is not None:
            return classified
        by_name = sector_of(carrier)
        if by_name is not None:
            return by_name
        return self.bus_sector(bus_carrier) if bus_carrier is not None else OTHER


def record_profile(path: Path) -> RecordProfile:
    """The profile of the record at `path`, computed once per record version."""
    return _cached_profile(str(path), record_state(path))


def refuse_undrawable(profile: RecordProfile, period: int | None, *, what: str) -> None:
    """Refuse an unsolved record (`what` says what the chart reads off the
    results), and a `period` the record does not have."""
    if not profile.solved:
        msg = f"the network is not solved; {what}"
        raise ChartRenderError(msg)
    if period is None:
        return
    if not profile.multi_period:
        msg = "period: the network has one period; leave period unset"
        raise ChartRenderError(msg)
    if period not in profile.periods:
        periods = ", ".join(str(p) for p in profile.periods)
        msg = f"period: the network has no period {period}; it has {periods}"
        raise ChartRenderError(msg)


@lru_cache(maxsize=_PROFILES_KEPT)
def _cached_profile(path: str, _state: str) -> RecordProfile:
    classification = _classification(Path(path))
    with record_sql(Path(path)) as sql:
        return _profile(sql, classification)


class Classification(BaseModel, frozen=True):
    """The `sectors` annotation as the profile reads it."""

    sectors: dict[str, str]
    unsure: tuple[str, ...]


def _classification(record: Path) -> Classification | None:
    """The decision model's sector per carrier, read off the record's `sectors`
    annotation (`services.networks.sector_annotation` writes it), None without
    one or with one of another format. A sector outside the options is dropped."""
    raw = read_annotation(record, SECTORS_ANNOTATION)
    if raw is None or raw.get("format") != SECTORS_FORMAT:
        return None
    entries = raw.get("sectors")
    if not isinstance(entries, dict):
        return None
    sectors: dict[str, str] = {}
    unsure: list[str] = []
    for name, entry in entries.items():
        if not isinstance(entry, dict) or entry.get("sector") not in SECTOR_OPTIONS:
            continue
        sectors[str(name)] = str(entry["sector"])
        confidence = entry.get("confidence")
        if isinstance(confidence, int | float) and confidence < UNSURE:
            unsure.append(str(name))
    return Classification(sectors=sectors, unsure=tuple(sorted(unsure)))


def _names(values: pd.Series) -> list[str]:
    """The distinct non-empty strings of `values`, sorted."""
    return sorted({str(v) for v in values if isinstance(v, str) and v})


def _profile(sql: RecordSQL, classification: Classification | None) -> RecordProfile:
    meta = sql.meta
    buses = _buses(sql)
    carriers = _carriers(sql)
    start, end, step = _snapshots(sql)
    classified = classification.sectors if classification else {}
    bus_carriers = _bus_carriers(sql, buses, classified, _loads(sql))
    seen = {b.sector for b in bus_carriers}
    atmosphere = _atmosphere(bus_carriers, buses)
    return RecordProfile(
        solved=bool(sql.outputs & RESULT_OUTPUTS),
        multi_period=meta.multi_period,
        stochastic=meta.stochastic,
        periods=tuple(p.period for p in meta.periods),
        scenarios=tuple(s.scenario for s in meta.scenarios),
        horizon=_horizon(sql),
        snapshot_count=sql.snapshot_count,
        snapshot_start=start,
        snapshot_end=end,
        snapshot_step=step,
        weighted_hours=_weighted_hours(sql),
        bus_count=len(buses),
        countries=tuple(_names(buses["country"])) if "country" in buses else (),
        components={c: _rows(sql, c) for c in sorted(sql.components)},
        carriers=tuple(sorted(set().union(*carriers.values()))),
        storage_carriers=tuple(
            sorted(set().union(*(carriers.get(c, set()) for c in _STORAGE)))
        ),
        generator_carriers=tuple(sorted(carriers.get("Generator", set()))),
        bus_carriers=bus_carriers,
        sectors=tuple(s for s in SECTORS if s in seen),
        atmosphere=atmosphere,
        emission_factors=_emission_factors(sql, atmosphere),
        co2_limit=_co2_limit(sql),
        classified=classification is not None,
        carrier_sectors=dict(classified),
        unsure=classification.unsure if classification else (),
    )


def _buses(sql: RecordSQL) -> pd.DataFrame:
    """`name`, `carrier`, and `unit` and `country` when the record has them."""
    if "Bus" not in sql.components:
        return pd.DataFrame(columns=["name", "carrier"])
    columns = sql.static_columns("Bus")
    wanted = ["name", "carrier", *(c for c in ("unit", "country") if c in columns)]
    # view and column names are internal, never caller input
    return sql.query(f"SELECT {', '.join(wanted)} FROM {sql.static('Bus')}")  # noqa: S608


def _rows(sql: RecordSQL, component: str) -> int:
    frame = sql.query(f"SELECT count(*) AS n FROM {sql.static(component)}")  # noqa: S608 our own view name
    return int(frame["n"].iloc[0])


def _carriers(sql: RecordSQL) -> dict[str, set[str]]:
    """Per component, the carriers its members use."""
    carriers: dict[str, set[str]] = {}
    for component in sorted(sql.components - _NOT_A_USER):
        if "carrier" not in sql.static_columns(component):
            continue
        view = sql.static(component)
        frame = sql.query(f"SELECT DISTINCT carrier FROM {view}")  # noqa: S608 our own view name
        carriers[component] = set(_names(frame["carrier"]))
    return carriers


def _bus_carriers(
    sql: RecordSQL,
    buses: pd.DataFrame,
    classified: Mapping[str, str],
    loads: Mapping[str, float],
) -> tuple[BusCarrierProfile, ...]:
    """One profile per bus carrier; its sector is the classified one when there
    is one (`Other` reads as none), else what the name rules say; `loads` is
    the energy drawn per bus carrier."""
    if buses.empty:
        return ()
    users: dict[str, set[str]] = {}
    bus_view = sql.static("Bus")
    for component in sorted(sql.connections):
        if "carrier" not in sql.static_columns(component):
            continue
        # view names are internal, never caller input
        frame = sql.query(
            "SELECT DISTINCT b.carrier AS bus_carrier, s.carrier AS carrier "  # noqa: S608
            f"FROM {sql.connections_of(component)} c "
            f"JOIN {sql.static(component)} s ON s.name = c.name "
            f"JOIN {bus_view} b ON b.name = c.bus"
        )
        for bus_carrier, carrier in zip(
            frame["bus_carrier"], frame["carrier"], strict=True
        ):
            if isinstance(carrier, str) and carrier:
                users.setdefault(str(bus_carrier), set()).add(carrier)
    profiles: list[BusCarrierProfile] = []
    for name, group in buses.groupby(buses["carrier"].astype(str), sort=True):
        unit = _unit_of(group["unit"]) if "unit" in group else None
        picked = classified.get(str(name))
        sector = (
            (None if picked == OTHER else picked)
            if picked is not None
            else sector_of(str(name))
        )
        # A declared unit decides; without one, a carbon bus is tonnes by name.
        mass = (
            _TONNE_UNIT.match(unit) is not None
            if unit is not None
            else sector == "Carbon"
        )
        profiles.append(
            BusCarrierProfile(
                name=str(name),
                unit=unit,
                mass=mass,
                sector=sector,
                bus_count=len(group),
                carriers=tuple(sorted(users.get(str(name), set()))),
                load=loads.get(str(name)),
            )
        )
    return tuple(profiles)


def _loads(sql: RecordSQL) -> dict[str, float]:
    """The energy the loads draw per bus carrier over the horizon: each load's
    `p_set` series weighted by the generators weighting, a static `p_set`
    standing for every snapshot. A stochastic record's scenarios are averaged."""
    if "Load" not in sql.components or "Load" not in sql.connections:
        return {}
    p_set = sql.attribute("p_set")
    weightings = sql.snapshot_weightings
    # view names are internal, never caller input
    frame = sql.query(
        "WITH series AS ("  # noqa: S608
        "SELECT l.name, l.scenario, SUM(l.value * w.generators) AS energy "
        f"FROM {p_set} l JOIN {weightings} w ON w.snapshot = l.snapshot "
        "AND w.period IS NOT DISTINCT FROM l.period "
        "WHERE l.snapshot IS NOT NULL GROUP BY l.name, l.scenario), "
        "statics AS (SELECT l.name, l.scenario, "
        f"l.value * (SELECT SUM(generators) FROM {weightings}) AS energy "
        f"FROM {p_set} l WHERE l.snapshot IS NULL), "
        "loads AS (SELECT name, scenario, energy FROM series UNION ALL "
        "SELECT st.name, st.scenario, st.energy FROM statics st "
        "WHERE NOT EXISTS (SELECT 1 FROM series s WHERE s.name = st.name "
        "AND s.scenario IS NOT DISTINCT FROM st.scenario)) "
        "SELECT b.carrier AS bus_carrier, "
        "SUM(ld.energy) / GREATEST(COUNT(DISTINCT ld.scenario), 1) AS energy "
        f"FROM loads ld JOIN {sql.connections_of('Load')} c ON c.name = ld.name "
        f"JOIN {sql.static('Bus')} b ON b.name = c.bus "
        "GROUP BY b.carrier"
    )
    return {
        str(carrier): float(energy)
        for carrier, energy in zip(frame["bus_carrier"], frame["energy"], strict=True)
        if isinstance(carrier, str) and carrier and not pd.isna(energy)
    }


def _atmosphere(
    bus_carriers: tuple[BusCarrierProfile, ...], buses: pd.DataFrame
) -> str | None:
    """The carbon mass bus carrier named `co2`, else one whose buses are named
    after the atmosphere, else None."""
    carbon = [b.name for b in bus_carriers if b.mass and b.sector == "Carbon"]
    for name in carbon:
        if name.lower() == _ATMOSPHERE:
            return name
    for name in carbon:
        named = buses.loc[buses["carrier"].astype(str) == name, "name"]
        if any(_ATMOSPHERE_IN_NAME in str(bus).lower() for bus in named):
            return name
    return None


def _emission_factors(sql: RecordSQL, atmosphere: str | None) -> dict[str, float]:
    """`co2_emissions` per carrier where it is set and not zero, the atmosphere's
    own carrier (pypsa-eur books the store there at -1) left out."""
    if "Carrier" not in sql.components:
        return {}
    if "co2_emissions" not in sql.static_columns("Carrier"):
        return {}
    frame = sql.query(f"SELECT name, co2_emissions FROM {sql.static('Carrier')}")  # noqa: S608 our own view name
    factors: dict[str, float] = {}
    for name, value in zip(frame["name"], frame["co2_emissions"], strict=True):
        if pd.isna(value) or float(value) == 0.0 or str(name) == atmosphere:
            continue
        factors[str(name)] = float(value)
    return factors


def _co2_limit(sql: RecordSQL) -> float | None:
    """The smallest upper bound a global constraint puts on `co2_emissions`."""
    if "GlobalConstraint" not in sql.components:
        return None
    columns = sql.static_columns("GlobalConstraint")
    if not {"carrier_attribute", "sense", "constant"} <= set(columns):
        return None
    frame = sql.query(
        "SELECT constant FROM "  # noqa: S608 our own view name
        f"{sql.static('GlobalConstraint')} WHERE carrier_attribute = 'co2_emissions' "
        "AND sense IN ('<=', '==')"
    )
    # a bound no network could reach (pypsa-earth's tutorial writes 1e21) is no cap
    bounds = [float(v) for v in frame["constant"] if not pd.isna(v) and v < _UNBOUNDED]
    return min(bounds) if bounds else None


def _unit_of(units: pd.Series) -> str | None:
    """The unit most of a bus carrier's buses declare, None when none does."""
    named = pd.Series([u.strip() for u in units if isinstance(u, str) and u.strip()])
    if named.empty:
        return None
    return str(named.mode().iloc[0])


def _snapshots(sql: RecordSQL) -> tuple[str | None, str | None, str | None]:
    """ISO start and end of a timestamp axis, and its step; Nones when positional."""
    if not sql.snapshot_is_timestamp:
        return None, None, None
    span = sql.query(
        f"SELECT MIN(snapshot) AS first, MAX(snapshot) AS last FROM {sql.snapshot_axis}"  # noqa: S608 our own view name
    )
    first, last = span["first"].iloc[0], span["last"].iloc[0]
    if pd.isna(first) or pd.isna(last):
        return None, None, None
    weightings = sql.snapshot_weightings
    # the first period only: the jump between periods is not a step
    sample = sql.query(
        f"SELECT snapshot FROM {weightings} "  # noqa: S608 our own view name
        f"WHERE period IS NOT DISTINCT FROM (SELECT MIN(period) FROM {weightings}) "
        f"ORDER BY snapshot LIMIT {_STEP_SAMPLE}"
    )
    return (
        pd.Timestamp(first).isoformat(),
        pd.Timestamp(last).isoformat(),
        _step(pd.DatetimeIndex(sample["snapshot"])),
    )


def _step(index: pd.DatetimeIndex) -> str | None:
    try:
        freq = pd.infer_freq(index)
    except (TypeError, ValueError):
        # fewer than three snapshots, or an axis pandas cannot read a step off
        return None
    return None if freq is None else str(freq)


def _weighted_hours(sql: RecordSQL) -> float | None:
    frame = sql.query(
        f"SELECT SUM(objective) AS hours FROM {sql.snapshot_weightings}"  # noqa: S608 our own view name
    )
    hours = frame["hours"].iloc[0]
    return None if pd.isna(hours) else float(hours)


def _horizon(sql: RecordSQL) -> int | None:
    """The planning horizon pypsa-eur's `n.meta` names, when it names exactly one.

    `wildcards.planning_horizons` is the run's own year; `scenario.planning_horizons`
    is the configured list, taken when it holds one year.
    """
    frame = sql.query(
        "SELECT key, json_extract(value, '$.planning_horizons') AS horizon "  # noqa: S608 our own view name
        f"FROM {sql.network_metadata} WHERE key IN ('wildcards', 'scenario')"
    )
    found = {
        str(key): json.loads(raw)
        for key, raw in zip(frame["key"], frame["horizon"], strict=True)
        if isinstance(raw, str)
    }
    for key in ("wildcards", "scenario"):
        value = found.get(key)
        if isinstance(value, list) and len(value) == 1:
            value = value[0]
        if isinstance(value, bool):
            continue
        if isinstance(value, int):
            return value
        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())
    return None
