"""Shared RecordProfile builders for catalogue and board tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from pypsa_app.backend.schemas.catalogue import BusCarrierProfile, RecordProfile

# A Monday, so an hourly year from it holds full weeks.
MONDAY = datetime(2013, 1, 7, tzinfo=UTC)


def bus(name: str, *, count: int = 1, load: float = 1.0, unit: str = "MW", mass=False):
    return BusCarrierProfile(
        name=name, unit=unit, mass=mass, bus_count=count, carriers=[], load=load
    )


def make(**over: Any) -> RecordProfile:
    base: dict[str, Any] = {
        "solved": True,
        "stochastic": False,
        "multi_period": False,
        "periods": [],
        "horizon": timedelta(days=365),
        "snapshot_count": 8760,
        "snapshot_start": MONDAY,
        "snapshot_end": MONDAY + timedelta(days=364, hours=23),
        "snapshot_step": timedelta(hours=1),
        "weighted_hours": 8760.0,
        "bus_count": 3,
        "countries": [],
        "components": {"Bus": 3},
        "carriers": [],
        "storage_carriers": [],
        "generator_carriers": [],
        "bus_carriers": [bus("AC", count=3)],
        "atmosphere": None,
        "emission_factors": {"gas": 0.2},
        "co2_limit": None,
    }
    return RecordProfile(**{**base, **over})
