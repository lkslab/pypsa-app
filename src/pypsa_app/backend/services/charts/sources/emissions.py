"""The `emissions` source: carbon emissions of one network by source.

Where the model books them decides how they are read, and the record profile
knows that:

- a record with an atmosphere bus carrier (`co2` on pypsa-eur and
  pypsa-earth) books every emission as a flow onto that bus, so
  `energy_balance` filtered to it and grouped by carrier is tonnes per
  source, removals negative. The storage on that bus is the accounting sink
  (pypsa-eur's `co2 atmosphere` store) and is left out. Carrier emission
  factors the bus never sees (a fuel-supply generator's) are left out too,
  and noted.
- a record without one carries the factor on `Carrier.co2_emissions`, so a
  generator's primary energy (its supply over its efficiency) times the
  factor is its emission, the way pypsa's primary-energy constraint counts
  it. The efficiency is the static value, as in that constraint: a
  time-varying efficiency is a registered divergence from the dispatch
  arithmetic.

Sources are drawn largest first, then removals below zero; the smallest pool
into one `other sources` / `other removals` bar per period, like the sankey's
`other` nodes, so the bars still add up to what the model books.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Final, cast

import pandas as pd

from pypsa_app.backend.schemas.charts import (
    ChartData,
    ChartSpec,
    EmissionsQuery,
    Encoding,
)
from pypsa_app.backend.services.charts.aggregate import UNASSIGNED, pair_frame
from pypsa_app.backend.services.charts.carriers import carrier_styles
from pypsa_app.backend.services.charts.compilers.bars import bars
from pypsa_app.backend.services.charts.compilers.facets import facet_panels
from pypsa_app.backend.services.charts.profile import (
    RecordProfile,
    record_profile,
    refuse_undrawable,
)
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.statistics.service import (
    MAX_ROWS,
    StatisticsResultTooLargeError,
)
from recordstats.engine import compute_statistics
from recordstats.query import COMPONENTS, StatisticsQuery
from recordstats.views import record_sql
from recordstats.vocabulary import StatisticsFilters

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pydantic import BaseModel

    from recordstats.vocabulary import SnapshotWindow

OTHER_SOURCES: Final = "other sources"
OTHER_REMOVALS: Final = "other removals"
# What tonnes of CO2 are called when the record's buses declare no unit.
MASS_UNIT: Final = "t_co2"
# Relative floor under which a value is float noise, not an emission.
_NOISE: Final = 1e-9
# Storage on the atmosphere bus is the accounting sink, never a source.
_SINKS: Final = ("Store", "StorageUnit")
_BOOKED: Final = tuple(c for c in COMPONENTS if c not in _SINKS)
_PREFIXES: Final = ("", "k", "M", "G", "T")
NO_EMISSIONS: Final = (
    "the network books no emissions: no CO2 atmosphere bus and no carrier "
    "with an emission factor"
)

# `{period: {carrier: tonnes}}`, the period None on a single-period record.
Buckets = dict[str | None, dict[str, float]]


class EmissionsSource:
    """Carbon emissions of one network, one bar per source."""

    name: Final = "emissions"
    description = (
        "Carbon emissions of one network by source: one bar per carrier, "
        "largest first, removals as negative bars; read off the CO2 atmosphere "
        "bus, or from the carriers' emission factors when the network has none."
    )
    query_model = EmissionsQuery

    def render(
        self,
        form: str,
        query: BaseModel,
        records: Sequence[Path],
        network_ids: Sequence[str],
        *,
        facet: str | None = None,  # noqa: ARG002
    ) -> ChartSpec:
        """Read the emissions, arrange each period's bars and compile them."""
        params = cast("EmissionsQuery", query)  # parse_definition validated it
        profile = record_profile(records[0])
        refuse_undrawable(
            profile, params.period, what="emissions are read off the optimised dispatch"
        )
        notes: list[str] = []
        if profile.atmosphere is not None:
            buckets, unit = _booked(profile, params, records, network_ids, notes)
        elif profile.emission_factors:
            buckets, unit = _from_factors(profile, params, records, network_ids, notes)
        else:
            raise ChartRenderError(NO_EMISSIONS)
        periods = (
            [str(p) for p in profile.periods if params.period in (None, p)]
            if profile.multi_period
            else [None]
        )
        panels: list[tuple[str | None, list[tuple[str, float]]]] = []
        for period in periods:
            values = buckets.get(period, {})
            arranged, panel_notes = _arrange(values, params.threshold, unit)
            prefix = f"{period}: " if period is not None else ""
            notes.extend(prefix + n for n in panel_notes)
            if arranged:
                panels.append((period, arranged))
            elif period is not None:
                notes.append(f"{prefix}nothing emitted or removed in this period")
        if not panels:
            msg = "nothing was emitted or removed in the window"
            raise ChartRenderError(msg)
        if profile.co2_limit is not None:
            notes.append(f"the network caps CO2 at {_amount(profile.co2_limit, unit)}")
        if params.period is not None:
            all_periods = ", ".join(str(p) for p in profile.periods)
            notes.append(f"period {params.period} drawn alone of {all_periods}")

        rows = [
            [period, carrier, value]
            for period, arranged in panels
            for carrier, value in arranged
        ]
        if len(panels) == 1 or len(periods) == 1:
            [(_period, arranged)] = panels
            frame = pd.DataFrame(rows, columns=["period", "carrier", "value"])
            drawn = bars(
                frame[["carrier", "value"]],
                Encoding(x="carrier"),
                unit,
                stacked=False,
                categories=[carrier for carrier, _ in arranged],
            )
            columns = ["carrier", "value"]
            data_rows = [row[1:] for row in rows]
        else:
            frame = pd.DataFrame(rows, columns=["period", "carrier", "value"])
            drawn = facet_panels(
                frame,
                Encoding(x="carrier", facet="period"),
                unit,
                "bar",
                order=[p for p, _ in panels if p is not None],
            )
            columns = ["period", "carrier", "value"]
            data_rows = rows
        carriers = {carrier for _p, arranged in panels for carrier, _v in arranged}
        return ChartSpec(
            source=self.name,
            form=form,
            option=drawn.option,
            height=drawn.height,
            unit=unit,
            notes=notes,
            carriers=carrier_styles(records, carriers),
            encoding=Encoding(x="carrier"),
            data=ChartData(columns=columns, rows=cast("list[list[object]]", data_rows)),
        )


def read_emissions(
    profile: RecordProfile,
    record: Path,
    network_id: str,
    window: SnapshotWindow | None = None,
) -> tuple[Buckets, str, list[str]]:
    """One network's emissions per period and carrier in tonnes, its unit and
    the notes on how they were read: off the atmosphere bus when the record
    has one, else from the carriers' emission factors."""
    notes: list[str] = []
    params = EmissionsQuery(window=window)
    if profile.atmosphere is not None:
        buckets, unit = _booked(profile, params, [record], [network_id], notes)
    elif profile.emission_factors:
        buckets, unit = _from_factors(profile, params, [record], [network_id], notes)
    else:
        raise ChartRenderError(NO_EMISSIONS)
    return buckets, unit, notes


def _booked(
    profile: RecordProfile,
    params: EmissionsQuery,
    records: Sequence[Path],
    network_ids: Sequence[str],
    notes: list[str],
) -> tuple[Buckets, str]:
    """What flows onto the atmosphere bus, per period and carrier, in tonnes."""
    atmosphere = cast("str", profile.atmosphere)
    keys = ("period", "carrier") if profile.multi_period else ("carrier",)
    frame, unit = pair_frame(
        "energy_balance",
        keys,
        records,
        network_ids,
        window=params.window,
        time_sum=True,
        components=_BOOKED,
        bus_carrier=atmosphere,
        allow_empty=True,
    )
    if frame.empty:
        msg = f"nothing is booked on the {atmosphere} bus in the window"
        raise ChartRenderError(msg)
    buckets: Buckets = {}
    period_of = frame["period"] if "period" in frame else [None] * len(frame)
    for p, c, v in zip(period_of, frame["carrier"], frame["value"], strict=True):
        bucket = buckets.setdefault(None if p is None else str(p), {})
        bucket[str(c)] = bucket.get(str(c), 0.0) + float(v)
    if not unit:
        unit = MASS_UNIT
        notes.append(f"the {atmosphere} buses declare no unit; tonnes assumed")
    if profile.emission_factors:
        listed = ", ".join(sorted(profile.emission_factors))
        notes.append(
            f"carrier emission factors on {listed} are not booked on the "
            f"{atmosphere} bus and are left out"
        )
    return buckets, unit


def _from_factors(
    profile: RecordProfile,
    params: EmissionsQuery,
    records: Sequence[Path],
    network_ids: Sequence[str],
    notes: list[str],
) -> tuple[Buckets, str]:
    """Each generator's supply over its static efficiency times its carrier's
    factor, per period and carrier, in tonnes."""
    (network_id,) = network_ids  # the registry already refuses several
    (record,) = records
    factors = profile.emission_factors
    query = StatisticsQuery(
        metric="supply",
        networks=[network_id],
        groupby=["carrier", "name"],
        groupby_time="sum",
        window=params.window,
        filters=StatisticsFilters(components=["Generator"], carrier=list(factors)),
    )
    frame = compute_statistics(query, [record]).frame
    if len(frame) > MAX_ROWS:
        raise StatisticsResultTooLargeError(len(frame), MAX_ROWS)
    if frame.empty:
        listed = ", ".join(sorted(factors))
        cap = (
            f"; the network caps CO2 at {_amount(profile.co2_limit, MASS_UNIT)}"
            if profile.co2_limit is not None
            else ""
        )
        msg = (
            f"nothing emitted: no generator of {listed} (the carriers with an "
            f"emission factor) dispatched in the window{cap}"
        )
        raise ChartRenderError(msg)
    if "scenario" in frame and (frame["scenario"] != frame["scenario"].iloc[0]).any():
        msg = (
            "the network has several scenarios; this chart draws one total, "
            "so use a source that keeps scenario as a dimension"
        )
        raise ChartRenderError(msg)
    efficiency = _static_efficiency(record, {str(n) for n in frame["name"]})
    buckets: Buckets = {}
    period_of = frame["period"] if "period" in frame else [None] * len(frame)
    for p, c, name, v in zip(
        period_of, frame["carrier"], frame["name"], frame["value"], strict=True
    ):
        carrier = str(c) if isinstance(c, str) and c else UNASSIGNED
        tonnes = float(v) / efficiency.get(str(name), 1.0) * factors[str(c)]
        bucket = buckets.setdefault(None if p is None else str(p), {})
        bucket[carrier] = bucket.get(carrier, 0.0) + tonnes
    notes.append(
        "emissions from generator output and carrier emission factors, "
        "at the static efficiency"
    )
    return buckets, MASS_UNIT


def _static_efficiency(record: Path, names: set[str]) -> dict[str, float]:
    """The static `efficiency` of the generators in `names`; absent means the
    default 1.0, so the caller falls back to it."""
    with record_sql(record) as sql:
        view = sql.attribute("efficiency")
        frame = sql.query(
            f"SELECT name, value FROM {view} WHERE snapshot IS NULL"  # noqa: S608 our own view name
        )
    return {
        str(n): float(v)
        for n, v in zip(frame["name"], frame["value"], strict=True)
        if str(n) in names and not pd.isna(v) and float(v) > 0
    }


def _arrange(
    values: dict[str, float], threshold: float, unit: str
) -> tuple[list[tuple[str, float]], list[str]]:
    """`values` as the bars of one period: sources largest first, then removals
    largest first, the small ones of each side pooled into an `other` bar or
    left out when even the pool stays under the floor; and the notes."""
    total = sum(abs(v) for v in values.values())
    live = {c: v for c, v in values.items() if abs(v) >= _NOISE * total}
    sources = sorted(((c, v) for c, v in live.items() if v > 0), key=lambda cv: -cv[1])
    removals = sorted(((c, v) for c, v in live.items() if v < 0), key=lambda cv: cv[1])
    if not sources and not removals:
        return [], []
    gross = sum(v for _c, v in sources)
    removed = -sum(v for _c, v in removals)
    floor = threshold * (gross or removed)
    notes: list[str] = []
    kept_sources = _pool(
        sources, floor, threshold, OTHER_SOURCES, "sources", unit, notes
    )
    kept_removals = _pool(
        removals, floor, threshold, OTHER_REMOVALS, "removals", unit, notes
    )
    if removals:
        notes.insert(
            0,
            f"net {_amount(gross - removed, unit)}: {_amount(gross, unit)} emitted, "
            f"{_amount(removed, unit)} removed",
        )
    else:
        notes.insert(0, f"{_amount(gross, unit)} emitted in total")
    return [*kept_sources, *kept_removals], notes


def _pool(
    side: list[tuple[str, float]],
    floor: float,
    threshold: float,
    other: str,
    word: str,
    unit: str,
    notes: list[str],
) -> list[tuple[str, float]]:
    kept = [(c, v) for c, v in side if abs(v) >= floor]
    small = [(c, v) for c, v in side if abs(v) < floor]
    if not small:
        return kept
    pooled = sum(v for _c, v in small)
    share = f"{threshold:.1%}"
    if abs(pooled) >= floor:
        notes.append(
            f"{len(small)} {word} under {share} of the gross pooled as "
            f"{other} ({_amount(abs(pooled), unit)})"
        )
        return [*kept, (other, pooled)]
    notes.append(
        f"{len(small)} {word} under {share} of the gross left out, too small "
        f"to pool ({_amount(abs(pooled), unit)})"
    )
    return kept


def _amount(value: float, unit: str) -> str:
    """`value unit` with an SI prefix on a tonne unit so the number stays short."""
    if not unit.lower().startswith("t") or abs(value) < 1000:  # noqa: PLR2004 one thousand
        return f"{value:.3g} {unit}".rstrip()
    step = 0
    scaled = value
    while abs(scaled) >= 1000 and step < len(_PREFIXES) - 1:  # noqa: PLR2004 one thousand
        scaled /= 1000
        step += 1
    return f"{scaled:.3g} {_PREFIXES[step]}{unit}"


SOURCE = EmissionsSource()
