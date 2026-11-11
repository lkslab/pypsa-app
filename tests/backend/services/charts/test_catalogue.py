"""The catalogue is pure: a profile goes in and entries come out."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.schemas.catalogue import BusCarrierProfile, RecordProfile
from pypsa_app.backend.services.charts import catalogue as catalogue_module
from pypsa_app.backend.services.charts import limits
from pypsa_app.backend.services.charts.catalogue import ENTRIES, catalogue
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.charts.registry import render_definition
from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.catalogue import CatalogueEntry
    from tests.recordstats.fixtures import FixtureStore

pytestmark = group_of("ac_dc_meshed")

# A Monday, so a hourly year from it holds full weeks at once.
MONDAY = datetime(2013, 1, 7, tzinfo=UTC)


def bus(name: str, *, count: int = 1, load: float = 1.0, unit: str = "MW", mass=False):
    return BusCarrierProfile(
        name=name, unit=unit, mass=mass, bus_count=count, carriers=[], load=load
    )


def make(**over: Any) -> RecordProfile:
    base: dict[str, Any] = {
        "solved": True,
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


def by_slug(entries: list[CatalogueEntry]) -> dict[str, CatalogueEntry]:
    return {e.slug: e for e in entries}


def drawn(entries: list[CatalogueEntry]) -> list[str]:
    return [e.slug for e in entries if e.definition is not None]


def test_solved_hourly_year_draws_the_eight() -> None:
    entries = by_slug(catalogue(make(), "n"))
    assert [s for s, e in entries.items() if e.definition] == [
        "energy-flows",
        "emissions",
        "balance-week",
        "balance-horizon",
        "cost-treemap",
        "commodity-prices",
        "price-duration",
        "capacity-map",
    ]
    week = entries["balance-week"].definition
    assert week.query.window.start == MONDAY
    assert week.query.window.end == MONDAY + timedelta(days=7)
    assert week.query.groupby_time == "none"
    assert week.fold == 12
    horizon = entries["balance-horizon"].definition
    assert horizon.query.step == "W"
    assert horizon.fold == 12
    prices = entries["commodity-prices"].definition
    assert prices.query.filters.bus_carrier == ["AC"]
    assert prices.query.weighting == "load"
    duration = entries["price-duration"].definition
    assert duration.marks.mean
    assert duration.marks.above == [100]
    assert duration.marks.below == [10]
    assert all(e.definition.networks == ["n"] for e in entries.values() if e.definition)


def test_order_slugs_and_roles() -> None:
    slugs = [e.slug for e in ENTRIES]
    assert len(set(slugs)) == len(slugs)
    assert slugs[0] == "energy-flows"
    assert slugs[-1] == "capacity-map"
    assert [e.slug for e in catalogue(make(), "n")] == slugs
    assert all(e.role.strip().endswith(".") for e in ENTRIES)


def test_unsolved_skips_everything() -> None:
    entries = catalogue(make(solved=False), "n")
    assert len(entries) == len(ENTRIES)
    assert {e.skipped for e in entries} == {"UNSOLVED"}
    assert all(e.definition is None for e in entries)


def test_multi_period_facets_and_one_total() -> None:
    entries = by_slug(catalogue(make(multi_period=True, periods=[2030, 2040]), "n"))
    assert entries["cost-treemap"].skipped == "ONE_TOTAL"
    assert entries["energy-flows"].skipped == "ONE_TOTAL"
    assert entries["capacity-map"].skipped == "ONE_TOTAL"
    assert entries["balance-week"].skipped == "NO_WEEK"
    assert entries["balance-horizon"].definition.facet == "period"
    assert entries["commodity-prices"].definition.facet == "period"
    assert entries["price-duration"].definition.facet == "period"


def test_too_many_periods() -> None:
    entries = by_slug(
        catalogue(make(multi_period=True, periods=list(range(2020, 2030))), "n")
    )
    for slug in (
        "balance-week",
        "balance-horizon",
        "commodity-prices",
        "price-duration",
        "emissions",
    ):
        assert entries[slug].skipped == "TOO_MANY_PERIODS"
    nine = by_slug(
        catalogue(make(multi_period=True, periods=list(range(2020, 2029))), "n")
    )
    assert nine["balance-week"].skipped == "NO_WEEK"
    assert nine["balance-horizon"].definition is not None


def test_max_panels_matches_the_render_limit() -> None:
    assert catalogue_module.MAX_PANELS == limits.MAX_PANELS


def test_weighted_snapshots_draw_totals() -> None:
    profile = make(
        snapshot_count=100,
        weighted_hours=4800.0,
        snapshot_step=timedelta(days=2),
    )
    entries = by_slug(catalogue(profile, "n"))
    assert entries["balance-week"].skipped == "NO_WEEK"
    horizon = entries["balance-horizon"].definition
    assert horizon.form == "bar"
    assert horizon.query.groupby_time == "sum"


def test_no_time_axis() -> None:
    entries = by_slug(
        catalogue(make(snapshot_start=None, snapshot_end=None, horizon=None), "n")
    )
    assert entries["balance-week"].skipped == "NO_TIME_AXIS"
    assert entries["balance-horizon"].definition.form == "bar"


def test_short_horizon_has_no_window_and_daily_step() -> None:
    profile = make(
        horizon=timedelta(days=5),
        snapshot_count=120,
        weighted_hours=120.0,
        snapshot_end=MONDAY + timedelta(days=4, hours=23),
    )
    entries = by_slug(catalogue(profile, "n"))
    assert entries["balance-week"].definition.query.window is None
    assert entries["balance-horizon"].definition.query.step == "D"


def test_a_wednesday_start_takes_the_next_monday() -> None:
    wednesday = datetime(2013, 1, 2, tzinfo=UTC)
    profile = make(
        snapshot_start=wednesday,
        snapshot_end=wednesday + timedelta(days=364, hours=23),
    )
    window = by_slug(catalogue(profile, "n"))["balance-week"].definition.query.window
    assert window.start == MONDAY
    assert window.end == MONDAY + timedelta(days=7)


def test_no_full_week_after_a_monday() -> None:
    profile = make(
        horizon=timedelta(days=8),
        snapshot_start=datetime(2013, 1, 2, tzinfo=UTC),
        snapshot_end=datetime(2013, 1, 9, 23, tzinfo=UTC),
        snapshot_count=192,
        weighted_hours=192.0,
    )
    assert by_slug(catalogue(profile, "n"))["balance-week"].skipped == "NO_WEEK"


def sector(count: int) -> RecordProfile:
    carriers = [bus("AC", count=5)] + [bus(f"h{i}", count=2) for i in range(count - 1)]
    return make(bus_carriers=carriers)


def test_sector_coupled_facets_by_bus_carrier() -> None:
    week = by_slug(catalogue(sector(3), "n"))["balance-week"].definition
    assert week.facet == "bus_carrier"
    assert week.query.groupby == ["carrier", "bus_carrier"]
    assert week.query.filters.bus_carrier == ["AC", "h0", "h1"]


def test_sector_coupled_beyond_the_cap_falls_back() -> None:
    week = by_slug(catalogue(sector(10), "n"))["balance-week"].definition
    assert week.facet is None
    assert week.query.groupby == ["carrier"]
    assert week.query.filters.bus_carrier == "AC"


def test_no_emissions() -> None:
    entries = by_slug(catalogue(make(emission_factors={}), "n"))
    assert entries["emissions"].skipped == "NO_EMISSIONS"
    atmosphere = by_slug(catalogue(make(emission_factors={}, atmosphere="co2"), "n"))[
        "emissions"
    ]
    assert atmosphere.definition is not None


def test_no_load_and_no_electricity() -> None:
    entries = by_slug(catalogue(make(bus_carriers=[bus("AC", load=0.0)]), "n"))
    assert entries["commodity-prices"].skipped == "NO_LOAD"
    assert entries["price-duration"].skipped == "NO_LOAD"
    entries = by_slug(catalogue(make(bus_carriers=[]), "n"))
    for slug in ("balance-week", "price-duration", "capacity-map"):
        assert entries[slug].skipped == "NO_ELECTRICITY"


def test_electricity_rule() -> None:
    assert make(bus_carriers=[bus("AC"), bus("DC", count=9)]).electricity == "AC"
    assert make(bus_carriers=[bus("DC", count=2), bus("H", count=5)]).electricity == "H"
    assert make(bus_carriers=[bus("b", count=2), bus("a", count=2)]).electricity == "a"
    co2 = bus("co2", count=9, mass=True, unit="t_co2")
    assert make(bus_carriers=[co2, bus("DC")]).electricity == "DC"
    assert make(bus_carriers=[co2]).electricity is None


@pytest.mark.parametrize(
    "fixture",
    ["ac_dc_meshed", "storage_hvdc", "model_energy", "multi_period", "scigrid_de"],
)
def test_every_drawn_definition_renders(
    stats_fixtures: FixtureStore, fixture: str
) -> None:
    member = stats_fixtures.get(fixture).members[0]
    profile = record_profile(member.record)
    for entry in catalogue(profile, member.id):
        if entry.definition is None:
            continue
        definition = parse_definition(entry.definition.model_dump(mode="json"))
        render_definition(definition, [member.record], [member.id])
