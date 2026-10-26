"""The comparison scorecard: headline indicators by scenario, each read
through the comparison's own `measure`, shaded by its change against the
reference."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import pandas as pd

from pypsa_app.backend.schemas.charts import ChartSpec, CompareQuery, Encoding
from pypsa_app.backend.services.charts.compilers.compare import (
    NETWORK,
    Indicator,
    scorecard,
)
from pypsa_app.backend.services.charts.quantity import (
    display_unit,
    format_number,
    scale_for,
)
from pypsa_app.backend.services.charts.sources.compare_measure import (
    measure,
    short_name,
)
from pypsa_app.backend.services.charts.spec import ChartRenderError, chart_data

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from pathlib import Path

    from pypsa_app.backend.services.charts.profile import RecordProfile

__all__ = ["scorecard_spec"]

# Carriers counted as renewable in the scorecard's generation share.
RENEWABLE: Final = re.compile(
    r"solar|wind|ror|run of river|hydro|geothermal|tidal|wave", re.IGNORECASE
)


# The scorecard.


def scorecard_spec(
    source: str,
    profiles: list[RecordProfile],
    records: Sequence[Path],
    networks: list[str],
    reference: str,
) -> ChartSpec:
    """Headline indicators by scenario, each read with the source's own
    measuring, the ones a network set lacks left out."""
    indicators: list[Indicator] = []
    notes: list[str] = []
    for spec in _INDICATORS:
        values: dict[str, float] = {}
        unit: str | None = None
        for profile, record, network in zip(profiles, records, networks, strict=True):
            try:
                value, unit_here = spec.read(profile, record, network)
            except ChartRenderError:
                continue
            if value is None:
                continue
            values[network] = value
            unit = unit or unit_here
        if len(values) < 2:  # noqa: PLR2004 a comparison of two or more
            continue
        divisor, unit_text = scale_for(max(abs(v) for v in values.values()), unit)
        indicators.append(
            Indicator(
                name=spec.name,
                unit=unit,
                values=values,
                lower_is_better=spec.lower_is_better,
                text={n: format_number(v / divisor) for n, v in values.items()},
                unit_text=unit_text,
            )
        )
    if not indicators:
        msg = "no indicator is measured on two of the networks"
        raise ChartRenderError(msg)
    drawn = scorecard(indicators, networks, reference)
    rows = [
        (n, i.name, v, display_unit(i.unit) if i.unit else None)
        for i in indicators
        for n, v in i.values.items()  # noqa: PD011 the indicator's own dict
    ]
    frame = pd.DataFrame(rows, columns=["network", "indicator", "value", "unit"])
    notes.append(
        "blue: better than the reference, red: worse; an indicator with no "
        "better side stays grey"
    )
    if reference != networks[0]:
        notes.append(f"shaded by the change against {short_name(reference)}")
    return ChartSpec(
        source=source,
        form="scorecard",
        option=drawn.option,
        height=drawn.height,
        notes=notes,
        encoding=Encoding(x=NETWORK),
        data=chart_data(frame),
    )


@dataclass(frozen=True)
class _IndicatorSpec:
    """A scorecard row: its name, its better side, and how one network reads it."""

    name: str
    lower_is_better: bool | None
    read: Callable[[RecordProfile, Path, str], tuple[float | None, str | None]]


def _total(
    query: CompareQuery, profile: RecordProfile, record: Path, network: str
) -> tuple[float | None, str | None]:
    measured = measure(query, profile, record, network)
    if measured.rows.empty:
        return None, None
    return float(measured.rows["value"].sum()), next(iter(measured.units.values()))


def _system_cost(
    profile: RecordProfile, record: Path, network: str
) -> tuple[float | None, str | None]:
    return _total(
        CompareQuery(metric="system_cost", by="none"), profile, record, network
    )


def _net_emissions(
    profile: RecordProfile, record: Path, network: str
) -> tuple[float | None, str | None]:
    if profile.atmosphere is None and not profile.emission_factors:
        return None, None
    return _total(CompareQuery(metric="emissions", by="none"), profile, record, network)


def _electricity(profile: RecordProfile) -> str | None:
    from pypsa_app.backend.services.charts.catalogue import (  # noqa: PLC0415 the catalogue imports the sources
        electricity_bus_carrier,
    )

    found = electricity_bus_carrier(profile)
    return None if found is None else found.name


def _power_price(
    profile: RecordProfile, record: Path, network: str
) -> tuple[float | None, str | None]:
    bus = _electricity(profile)
    if bus is None:
        return None, None
    measured = measure(
        CompareQuery(metric="prices", by="bus_carrier", bus_carrier=bus),
        profile,
        record,
        network,
    )
    if measured.rows.empty:
        return None, None
    return float(measured.rows["value"].mean()), next(iter(measured.units.values()))


def _renewable_share(
    profile: RecordProfile, record: Path, network: str
) -> tuple[float | None, str | None]:
    bus = _electricity(profile)
    if bus is None:
        return None, None
    measured = measure(
        CompareQuery(
            metric="supply",
            by="carrier",
            bus_carrier=bus,
            components=["Generator", "StorageUnit"],
        ),
        profile,
        record,
        network,
    )
    rows = measured.rows
    total = rows["value"].sum()
    if not total:
        return None, None
    green = rows.loc[rows["group"].str.contains(RENEWABLE), "value"].sum()
    return float(green / total * 100.0), "%"


def _expanded(
    profile: RecordProfile, record: Path, network: str
) -> tuple[float | None, str | None]:
    bus = _electricity(profile)
    return _total(
        CompareQuery(
            metric="expanded_capacity",
            by="none",
            components=["Generator"],
            bus_carrier=bus,
        ),
        profile,
        record,
        network,
    )


def _storage_energy(
    profile: RecordProfile, record: Path, network: str
) -> tuple[float | None, str | None]:
    if not profile.storage_carriers:
        return None, None
    return _total(
        CompareQuery(
            metric="optimal_capacity",
            by="none",
            storage=True,
            components=["StorageUnit", "Store"],
        ),
        profile,
        record,
        network,
    )


def _hydrogen(
    profile: RecordProfile, record: Path, network: str
) -> tuple[float | None, str | None]:
    h2 = [b.name for b in profile.bus_carriers if b.sector == "Hydrogen" and not b.mass]
    if not h2:
        return None, None
    return _total(
        CompareQuery(
            metric="energy_balance",
            by="none",
            bus_carrier=h2,
            direction="supply",
            components=["Link", "Generator"],
        ),
        profile,
        record,
        network,
    )


def _curtailed(
    profile: RecordProfile, record: Path, network: str
) -> tuple[float | None, str | None]:
    return _total(
        CompareQuery(metric="curtailment", by="none", components=["Generator"]),
        profile,
        record,
        network,
    )


# Which side of an indicator is the better one.
_LOWER: Final = True
_HIGHER: Final = False

_INDICATORS: Final = (
    _IndicatorSpec("System cost", _LOWER, _system_cost),
    _IndicatorSpec("Net CO2 emissions", _LOWER, _net_emissions),
    _IndicatorSpec("Mean electricity price", _LOWER, _power_price),
    _IndicatorSpec("Renewable share of electricity", _HIGHER, _renewable_share),
    _IndicatorSpec("New generation capacity", None, _expanded),
    _IndicatorSpec("Storage energy capacity", None, _storage_energy),
    _IndicatorSpec("Hydrogen production", None, _hydrogen),
    _IndicatorSpec("Curtailment", _LOWER, _curtailed),
)
