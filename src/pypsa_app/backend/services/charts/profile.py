"""The record profile: what a record holds, composed from `recordstats` reads."""

from __future__ import annotations

from functools import lru_cache
from typing import TYPE_CHECKING

import numpy as np

from pypsa_app.backend.schemas.catalogue import (
    BusCarrierProfile,
    NetworkCatalogue,
    RecordProfile,
)
from pypsa_app.backend.schemas.charts import StatisticsChart
from pypsa_app.backend.services.charts.catalogue import catalogue
from pypsa_app.backend.workdir.record import record_version
from recordstats import (
    StatisticsParams,
    StatisticsQuery,
    atmosphere_carrier,
    open_record,
)

if TYPE_CHECKING:
    from pathlib import Path


_CACHE_SIZE = 64


def _build(record: Path) -> RecordProfile:
    with open_record(record) as reader:
        summaries = reader.bus_carrier_summaries()
        snapshots = reader.snapshot_summary()
        components = reader.component_counts()
        carriers = (
            reader.static("Carrier", [])["name"].astype(str).tolist()
            if "Carrier" in reader.components
            else []
        )
        storage = sorted(
            {
                *reader.asset_carriers("Store", energy_only=True),
                *reader.asset_carriers("StorageUnit", energy_only=True),
            }
        )
        return RecordProfile(
            solved=reader.has_results,
            stochastic=reader.meta.stochastic,
            multi_period=reader.meta.multi_period,
            periods=[p.period for p in reader.meta.periods],
            horizon=snapshots.horizon,
            snapshot_count=snapshots.count,
            snapshot_start=snapshots.start,
            snapshot_end=snapshots.end,
            snapshot_step=snapshots.step,
            weighted_hours=snapshots.weighted_hours,
            bus_count=components.get("Bus", 0),
            countries=list(reader.countries()),
            components=components,
            carriers=sorted(carriers),
            storage_carriers=storage,
            generator_carriers=list(reader.asset_carriers("Generator")),
            bus_carriers=[
                BusCarrierProfile(
                    name=s.name,
                    unit=s.unit,
                    mass=s.mass,
                    bus_count=s.bus_count,
                    carriers=list(s.carriers),
                    load=s.load,
                )
                for s in summaries
            ],
            atmosphere=atmosphere_carrier(summaries),
            emission_factors=reader.emission_factors(),
            co2_limit=reader.co2_limit(),
        )


@lru_cache(maxsize=_CACHE_SIZE)
def _cached(record: Path, version: str) -> RecordProfile:  # noqa: ARG001
    return _build(record)


def record_profile(record: Path) -> RecordProfile:
    """The profile of the record at `record`, cached by path and record version."""
    return _cached(record.resolve(), record_version(record))


@lru_cache(maxsize=_CACHE_SIZE)
def _has_prices(record: Path, version: str, params_json: str) -> bool:  # noqa: ARG001
    params = StatisticsParams.model_validate_json(params_json)
    query = StatisticsQuery(
        networks=["record"], **params.model_dump(exclude_unset=True)
    )
    with open_record(record) as reader:
        values = reader.statistics(query).frame["value"]
    return bool(np.isfinite(values).any())


def network_catalogue(record: Path, network: str) -> NetworkCatalogue:
    """The profile of `record` and every catalogue entry over it, for `network`."""
    profile = record_profile(record)
    entries = catalogue(profile, network)
    for entry in entries:
        definition = entry.definition
        # The weights include branch withdrawals from AC into low voltage,
        # which are absent from the profile's direct Load totals.
        if (
            entry.slug == "price-duration"
            and isinstance(definition, StatisticsChart)
            and not _has_prices(
                record.resolve(),
                record_version(record),
                definition.query.model_dump_json(exclude_unset=True),
            )
        ):
            entry.definition = None
            entry.skipped = "NO_LOAD"
    return NetworkCatalogue(profile=profile, entries=entries)
