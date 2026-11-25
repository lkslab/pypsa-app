"""Catalogue schemas: the record profile and the charts a network can draw."""

from __future__ import annotations

from datetime import datetime, timedelta  # noqa: TC003
from typing import Literal

from pydantic import BaseModel, computed_field

from pypsa_app.backend.schemas.charts import ChartDefinition  # noqa: TC001

__all__ = [
    "BusCarrierProfile",
    "CatalogueEntry",
    "NetworkCatalogue",
    "RecordProfile",
    "SkipReason",
]

SkipReason = Literal[
    "UNSOLVED",
    "NO_ELECTRICITY",
    "NO_LOAD",
    "NO_WEEK",
    "NO_EMISSIONS",
    "NO_STORAGE",
    "NO_GENERATOR",
    "ONE_TOTAL",
    "TOO_MANY_PERIODS",
    "NO_TIME_AXIS",
    "NOT_FLAT",
    "TOO_MANY_SNAPSHOTS",
    "FEW_MEMBERS",
    "TOO_MANY_MEMBERS",
    "STOCHASTIC",
]


class BusCarrierProfile(BaseModel, frozen=True):
    """One bus carrier: its unit, buses, the asset carriers on it and its load."""

    name: str
    unit: str | None
    mass: bool
    bus_count: int
    carriers: list[str]
    load: float


class RecordProfile(BaseModel, frozen=True):
    """What a record holds, as far as choosing charts for it needs."""

    solved: bool
    stochastic: bool
    multi_period: bool
    periods: list[int]
    horizon: timedelta | None
    snapshot_count: int
    snapshot_start: datetime | None
    snapshot_end: datetime | None
    snapshot_step: timedelta | None
    weighted_hours: float
    bus_count: int
    countries: list[str]
    components: dict[str, int]
    carriers: list[str]
    storage_carriers: list[str]
    generator_carriers: list[str]
    bus_carriers: list[BusCarrierProfile]
    atmosphere: str | None
    emission_factors: dict[str, float]
    co2_limit: float | None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def electricity(self) -> str | None:
        """`AC` when present, else the non-mass bus carrier with the most buses."""
        names = {b.name for b in self.bus_carriers}
        if "AC" in names:
            return "AC"
        energy = [b for b in self.bus_carriers if not b.mass]
        if not energy:
            return None
        return min(energy, key=lambda b: (-b.bus_count, b.name)).name


class CatalogueEntry(BaseModel):
    """One chart the catalogue offers: drawn from `definition`, or `skipped`."""

    slug: str
    title: str
    role: str
    definition: ChartDefinition | None = None
    skipped: SkipReason | None = None


class NetworkCatalogue(BaseModel):
    """A network's profile and every catalogue entry over it."""

    profile: RecordProfile
    entries: list[CatalogueEntry]
