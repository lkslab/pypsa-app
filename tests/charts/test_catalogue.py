"""The plot catalogue: which #412 plot applies to a record and how it is drawn."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.services.charts.catalogue import (
    NO_ELECTRICITY,
    NO_FAMILY,
    NO_LOAD,
    NO_STORAGE,
    NO_WEEK,
    NOT_BUILT,
    ONE_TOTAL,
    PLOTS,
    RETIRED,
    SECTOR_BALANCE_SERIES,
    TOO_MANY_PERIODS,
    UNSOLVED,
    catalogue,
    coarse_step,
    electricity_bus_carrier,
    week_window,
)
from pypsa_app.backend.services.charts.profile import (
    BusCarrierProfile,
    RecordProfile,
    record_profile,
)

if TYPE_CHECKING:
    from tests.statistics.fixtures import FixtureStore


def bus(name: str, **overrides: Any) -> BusCarrierProfile:
    fields: dict[str, Any] = {
        "name": name,
        "unit": None,
        "mass": False,
        "sector": "Power",
        "bus_count": 1,
        "carriers": (),
        "load": 1.0,
    }
    return BusCarrierProfile(**{**fields, **overrides})


def profile(**overrides: Any) -> RecordProfile:
    """A solved hourly year over one AC bus, with what `overrides` changes."""
    fields: dict[str, Any] = {
        "solved": True,
        "multi_period": False,
        "stochastic": False,
        "periods": (),
        "scenarios": (),
        "horizon": None,
        "snapshot_count": 8760,
        "snapshot_start": "2013-01-01T00:00:00",
        "snapshot_end": "2013-12-31T23:00:00",
        "snapshot_step": "h",
        "weighted_hours": 8760.0,
        "bus_count": 1,
        "countries": (),
        "components": {"Bus": 1, "Generator": 2, "Load": 1},
        "carriers": ("wind", "gas"),
        "storage_carriers": (),
        "generator_carriers": ("wind", "gas"),
        "bus_carriers": (bus("AC"),),
        "sectors": ("Power",),
        "atmosphere": None,
        "emission_factors": {"gas": 0.2},
        "co2_limit": None,
        "classified": False,
        "carrier_sectors": {},
        "unsure": (),
    }
    return RecordProfile(**{**fields, **overrides})


def test_the_fourteen_in_order_with_clean_slugs() -> None:
    assert [p.number for p in PLOTS] == list(range(1, 15))
    assert len({p.slug for p in PLOTS}) == len(PLOTS)
    assert all(
        "--" not in p.slug and p.slug.startswith(f"{p.number:02d}-") for p in PLOTS
    )
    assert {p.number for p in PLOTS if p.applies(profile()) == NOT_BUILT} == {8}
    assert {p.number for p in PLOTS if p.applies(profile()) == RETIRED} == {1}


def test_only_the_technology_costs_leave_a_choice_to_the_decision_model() -> None:
    assert {p.slug: p.decides for p in PLOTS if p.decides} == {
        "11-technology-assumptions": ("family",)
    }


def test_technology_costs_need_two_of_one_family() -> None:
    (plot,) = [p for p in PLOTS if p.number == 11]
    assert plot.applies(profile()) == NO_FAMILY
    heat = profile(carriers=("rural gas boiler", "rural air heat pump", "AC"))
    assert plot.applies(heat) is None
    definition = plot.definition(heat, "n")
    assert (definition.source, definition.form, definition.query) == (
        "technology_costs",
        "bar",
        {},
    )


def test_a_solved_hourly_year_gets_every_built_plot() -> None:
    entries = catalogue(profile(), "n")
    by_number = {e.plot.number: e for e in entries}
    drawn = {n for n, e in by_number.items() if e.definition is not None}
    assert drawn == {2, 3, 4, 5, 6, 7, 9, 13, 14}
    week = by_number[4].definition
    assert week is not None
    assert week.query["filters"] == {"bus_carrier": "AC"}
    assert week.query["fold"] == 12
    assert week.query["window"] == {
        "start": "2013-01-07T00:00:00",
        "end": "2013-01-14T00:00:00",
    }
    horizon = by_number[5].definition
    assert horizon is not None
    assert horizon.query["step"] == "W"
    assert horizon.query["groupby_time"] == "mean"
    assert horizon.facet is None
    prices = by_number[7].definition
    assert prices is not None
    assert prices.query["filters"] == {"bus_carrier": ["AC"]}
    curve = by_number[9].definition
    assert curve is not None
    assert curve.form == "duration_curve"
    assert curve.query["step"] == "snapshot"
    assert curve.query["marks"] == {"mean": True, "above": [100.0], "below": [10.0]}


def test_an_unsolved_record_draws_nothing_since_the_graph_retired() -> None:
    entries = catalogue(profile(solved=False), "n")
    assert [e.plot.number for e in entries if e.definition is not None] == []
    assert [e.skipped for e in entries if e.plot.number == 1] == [RETIRED]
    assert {e.skipped for e in entries if e.plot.number in (2, 3, 4, 5, 6, 7, 9)} == {
        UNSOLVED
    }


def test_the_electricity_carrier_is_the_biggest_power_one_ac_first() -> None:
    carriers = (
        bus("low voltage", bus_count=4),
        bus("AC", bus_count=4, load=None),
        bus("co2", mass=True, sector="Carbon", bus_count=9),
        bus("heat", sector="Heat", bus_count=20),
    )
    picked = electricity_bus_carrier(profile(bus_carriers=carriers))
    assert picked is not None
    assert picked.name == "AC"
    # a market model: the 286-bus grid before the six-bus market carrier
    market = (bus("electricity", bus_count=6), bus("AC", bus_count=286))
    picked = electricity_bus_carrier(profile(bus_carriers=market))
    assert picked is not None
    assert picked.name == "AC"
    assert (
        electricity_bus_carrier(profile(bus_carriers=(bus("heat", sector="Heat"),)))
        is None
    )
    skipped = {
        e.plot.number: e.skipped for e in catalogue(profile(bus_carriers=()), "n")
    }
    assert skipped[4] == skipped[5] == skipped[9] == NO_ELECTRICITY
    assert skipped[7] == NO_LOAD


def test_weighted_snapshots_have_no_week_and_draw_the_horizon_as_is() -> None:
    weighted = profile(
        snapshot_count=9, weighted_hours=8760.0, snapshot_end="2013-12-01T00:00:00"
    )
    assert week_window(weighted) is None
    assert coarse_step(weighted) is None
    skipped = {e.plot.number: e.skipped for e in catalogue(weighted, "n")}
    assert skipped[4] == NO_WEEK.format(hours=8760 / 9)
    assert skipped[5] is None
    horizon = next(e.definition for e in catalogue(weighted, "n") if e.plot.number == 5)
    assert horizon is not None
    assert horizon.query["groupby_time"] == "none"
    assert "step" not in horizon.query


def test_a_short_horizon_draws_the_whole_of_it() -> None:
    day = profile(
        snapshot_count=48,
        weighted_hours=24.0,
        snapshot_start="2024-06-04T23:00:00",
        snapshot_end="2024-06-05T22:30:00",
        snapshot_step="30min",
    )
    assert week_window(day) is None
    assert coarse_step(day) == "snapshot"
    week = next(e.definition for e in catalogue(day, "n") if e.plot.number == 4)
    assert week is not None
    assert "window" not in week.query


def test_a_week_starts_on_the_first_full_monday() -> None:
    assert week_window(profile(snapshot_start="2013-01-07T00:00:00")) == {
        "start": "2013-01-07T00:00:00",
        "end": "2013-01-14T00:00:00",
    }
    # too short for a Monday week to fit: the horizon from its first snapshot
    assert week_window(
        profile(
            snapshot_start="2013-01-02T00:00:00", snapshot_end="2013-01-12T00:00:00"
        )
    ) == {"start": "2013-01-02T00:00:00", "end": "2013-01-09T00:00:00"}
    assert coarse_step(profile(snapshot_end="2013-01-10T00:00:00")) == "D"


def test_periods_facet_the_statistics_plots_and_block_the_treemap() -> None:
    periods = profile(
        multi_period=True,
        periods=(2030, 2040),
        snapshot_count=48,
        weighted_hours=48.0,
        snapshot_start="2030-01-01T00:00:00",
        snapshot_end="2040-01-01T23:00:00",
    )
    entries = {e.plot.number: e for e in catalogue(periods, "n")}
    assert entries[6].skipped == ONE_TOTAL
    for number in (4, 5, 7, 9):
        definition = entries[number].definition
        assert definition is not None, number
        assert definition.facet == "period"
    assert "window" not in entries[4].definition.query  # type: ignore[union-attr]
    many = profile(multi_period=True, periods=tuple(range(2020, 2040, 2)))
    assert catalogue(many, "n")[4].skipped == TOO_MANY_PERIODS


def test_storage_and_emissions_rules() -> None:
    skipped = {e.plot.number: e.skipped for e in catalogue(profile(), "n")}
    assert skipped[12] == NO_STORAGE
    assert skipped[3] is None
    nothing = profile(atmosphere=None, emission_factors={})
    assert catalogue(nothing, "n")[2].skipped is not None
    # a CO2 store is mass, not a dispatch: it does not count as storage
    carbon = profile(
        storage_carriers=("co2 stored",),
        bus_carriers=(
            bus("AC"),
            bus("co2", mass=True, sector="Carbon", carriers=("co2 stored",)),
        ),
    )
    assert catalogue(carbon, "n")[11].skipped == NO_STORAGE
    battery = profile(storage_carriers=("battery",))
    entry = catalogue(battery, "n")[11]
    assert entry.definition is not None
    assert entry.definition.form == "storage"
    assert entry.definition.query == {}


@pytest.mark.parametrize("fixture", ["ac_dc_meshed", "model_energy", "multi_period"])
def test_every_definition_over_a_fixture_validates(
    stats_fixtures: FixtureStore, fixture: str
) -> None:
    path = stats_fixtures.get(fixture).records[0]
    entries = catalogue(record_profile(path), "n")
    assert any(e.definition is not None for e in entries)
    for entry in entries:
        assert (entry.definition is None) == (entry.skipped is not None)


def test_every_plot_has_a_role_sentence() -> None:
    roles = [p.role for p in PLOTS]
    assert all(r and r[0].isupper() and r.endswith(".") for r in roles)
    assert len(set(roles)) == len(roles)


def test_capacity_by_region_draws_every_sector_of_a_sector_coupled_model() -> None:
    plot = next(p for p in PLOTS if p.slug == "14-capacity-by-region")
    one = plot.definition(profile(), "n")
    assert (one.source, one.form, one.query) == ("capacity_map", "capacity_map", {})
    coupled = profile(bus_carriers=(bus("AC"), bus("heat", sector="Heat")))
    assert plot.definition(coupled, "n").query == {"sector": ["all"]}
    assert plot.applies(profile(multi_period=True)) is not None
    assert plot.applies(profile(solved=False)) is not None


def test_a_sector_coupled_model_balances_every_sector_in_panels() -> None:
    coupled = profile(
        bus_carriers=(
            bus("AC"),
            bus("heat", sector="Heat"),
            bus("gas", sector="Fuels", load=None),
            bus("co2", mass=True, sector="Carbon"),
        ),
        sectors=("Power", "Heat", "Fuels", "Carbon"),
    )
    by_number = {e.plot.number: e for e in catalogue(coupled, "n")}
    for number in (4, 5):
        definition = by_number[number].definition
        assert definition is not None
        assert definition.facet == "sector"
        assert definition.query["groupby"] == ["carrier", "bus_carrier"]
        # the energy bus carriers of the sectors with a load; the fuel sector
        # feeds them and shows there, mass is left out
        assert definition.query["filters"] == {"bus_carrier": ["AC", "heat"]}
        assert definition.query["fold"] == SECTOR_BALANCE_SERIES
    # periods take the panels: the electricity balance, one per period
    periods = profile(
        bus_carriers=(bus("AC"), bus("heat", sector="Heat")),
        multi_period=True,
        periods=(2030, 2040),
    )
    horizon = next(e.definition for e in catalogue(periods, "n") if e.plot.number == 5)
    assert horizon is not None
    assert horizon.facet == "period"
    assert horizon.query["filters"] == {"bus_carrier": "AC"}
