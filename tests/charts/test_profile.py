"""The record profile: what a chart source knows about a record before drawing."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.kernel.record import write_annotation, write_network_record
from pypsa_app.backend.services.charts import profile as profile_module
from pypsa_app.backend.services.charts.profile import (
    _TONNE_UNIT,
    MASS_BY_NAME,
    SECTORS_ANNOTATION,
    SECTORS_FORMAT,
    BusCarrierProfile,
    RecordProfile,
    record_profile,
)
from tests.helpers.networks import example_network

if TYPE_CHECKING:
    from pathlib import Path

    from tests.statistics.fixtures import FixtureStore


# What ac_dc_meshed's loads draw over its ten hours, from `n.loads_t.p_set`.
AC_DC_LOAD = 32547.628084


def profile_of(store: FixtureStore, fixture: str) -> RecordProfile:
    return record_profile(store.get(fixture).records[0])


def bus_carrier(profile: RecordProfile, name: str) -> BusCarrierProfile:
    (found,) = [b for b in profile.bus_carriers if b.name == name]
    return found


def test_solved_hourly_power_network(stats_fixtures: FixtureStore) -> None:
    profile = profile_of(stats_fixtures, "ac_dc_meshed")
    assert profile.version == 2
    assert not profile.classified
    assert profile.carrier_sectors == {}
    assert profile.unsure == ()
    assert profile.solved
    assert not profile.multi_period
    assert not profile.stochastic
    assert profile.periods == ()
    assert profile.scenarios == ()
    assert profile.horizon is None
    assert profile.snapshot_count == 10
    assert profile.snapshot_start == "2015-01-01T00:00:00"
    assert profile.snapshot_end == "2015-01-01T09:00:00"
    assert profile.snapshot_step == "h"
    assert profile.weighted_hours == pytest.approx(10.0)
    assert profile.bus_count == 9
    assert profile.countries == ("DE", "NO", "UK")
    assert profile.components["Bus"] == 9
    assert profile.components["Generator"] == 6
    assert {"wind", "gas", "load"} <= set(profile.carriers)
    assert profile.storage_carriers == ()
    assert profile.generator_carriers == ("gas", "wind")
    assert [b.name for b in profile.bus_carriers] == ["AC", "DC"]
    assert profile.sectors == ("Power",)
    assert profile.energy_only
    # no CO2 bus: emissions are the generators' primary energy times the factor
    assert profile.atmosphere is None
    assert profile.emission_factors == {"gas": pytest.approx(0.24)}
    assert profile.co2_limit == pytest.approx(1000.0)
    assert profile.mass_bus_carriers == {}
    ac = bus_carrier(profile, "AC")
    assert ac.sector == "Power"
    assert ac.bus_count == 6
    assert ac.unit is None
    assert not ac.mass
    # the loads' p_set series weighted by the generators weighting, in MWh
    assert ac.load == pytest.approx(AC_DC_LOAD)
    assert bus_carrier(profile, "DC").load is None
    assert {"gas", "wind", "load", "DC"} <= set(ac.carriers)
    assert ac.carriers == tuple(sorted(ac.carriers))


def test_sector_coupled_network_names_mass_carriers_and_sectors(
    stats_fixtures: FixtureStore,
) -> None:
    profile = profile_of(stats_fixtures, "carbon_management")
    assert profile.solved
    assert profile.horizon == 2050
    assert profile.snapshot_step == "3h"
    assert "DE" in profile.countries
    assert not profile.energy_only
    mass = profile.mass_bus_carriers
    assert mass
    assert all(_TONNE_UNIT.match(unit) for unit in mass.values())
    assert {"co2", "co2 stored"} <= set(mass)
    assert bus_carrier(profile, "co2 stored").unit == "t_co2"
    assert bus_carrier(profile, "AC").unit == "MWh_el"
    assert {"Carbon", "Industry", "Power", "Heat"} <= set(profile.sectors)
    assert list(profile.sectors) == [
        s
        for s in (
            "Power",
            "Heat",
            "Transport",
            "Industry",
            "Hydrogen",
            "Fuels",
            "Carbon",
        )
        if s in profile.sectors
    ]
    assert "H2 Electrolysis" in bus_carrier(profile, "H2").carriers
    assert "battery" in profile.storage_carriers
    # emissions are booked on the atmosphere bus; its own carrier's -1 is the
    # store's bookkeeping, not an emission factor
    assert profile.atmosphere == "co2"
    assert "co2" not in profile.emission_factors
    assert profile.emission_factors["geothermal"] == pytest.approx(0.03)
    # the tightest of its CO2 constraints: the primary-energy cap of zero
    assert profile.co2_limit == 0.0


def test_multi_period_network_names_its_periods(stats_fixtures: FixtureStore) -> None:
    profile = profile_of(stats_fixtures, "multi_period")
    assert profile.multi_period
    assert profile.periods == (2030, 2035, 2040)
    assert profile.snapshot_count == 9
    # the step is read within the first period, not across the period jump
    assert profile.snapshot_step == "h"
    assert profile.snapshot_start == "2030-01-01T00:00:00"
    assert profile.weighted_hours == pytest.approx(27.0)
    assert profile.sectors == ("Power", "Hydrogen", "Fuels")


def test_stochastic_network_names_its_scenarios(stats_fixtures: FixtureStore) -> None:
    profile = profile_of(stats_fixtures, "stochastic_network")
    assert profile.stochastic
    assert profile.scenarios == ("high", "low", "med")
    assert profile.bus_count == 1
    assert profile.components["Bus"] == 1


def test_network_without_a_country_column_has_no_countries(
    stats_fixtures: FixtureStore,
) -> None:
    profile = profile_of(stats_fixtures, "scigrid_de")
    assert profile.countries == ()
    assert profile.bus_count == 585
    assert profile.sectors == ("Power",)
    assert profile.storage_carriers == ("Pumped Hydro",)


def test_unsolved_record_is_not_solved(tmp_path: Path) -> None:
    record = tmp_path / "unsolved"
    write_network_record(example_network("ac_dc_meshed"), record)
    profile = record_profile(record)
    assert not profile.solved
    assert profile.bus_count == 9
    assert profile.snapshot_step == "h"


def test_carbon_bus_without_a_unit_is_mass_by_name(tmp_path: Path) -> None:
    n = example_network("ac_dc_meshed")
    n.add("Carrier", "co2")
    n.add("Bus", "atmosphere", carrier="co2")
    n.buses["unit"] = ""
    record = tmp_path / "earth-like"
    write_network_record(n, record)
    profile = record_profile(record)
    assert profile.mass_bus_carriers == {"co2": MASS_BY_NAME}
    assert bus_carrier(profile, "co2").unit is None
    assert not bus_carrier(profile, "AC").mass
    assert profile.atmosphere == "co2"


def test_atmosphere_is_found_by_bus_name_when_the_carrier_is_named_otherwise(
    tmp_path: Path,
) -> None:
    n = example_network("ac_dc_meshed")
    n.add("Carrier", ["co2 stored", "emissions"])
    n.add("Bus", "co2 atmosphere", carrier="emissions", unit="t_co2")
    n.add("Bus", "DE co2 stored", carrier="co2 stored", unit="t_co2")
    record = tmp_path / "renamed"
    write_network_record(n, record)
    profile = record_profile(record)
    assert set(profile.mass_bus_carriers) == {"co2 stored", "emissions"}
    assert profile.atmosphere == "emissions"


def test_a_placeholder_co2_cap_counts_as_no_cap(tmp_path: Path) -> None:
    n = example_network("ac_dc_meshed")
    n.c.global_constraints.static.loc["co2_limit", "constant"] = 1e21
    record = tmp_path / "uncapped"
    write_network_record(n, record)
    assert record_profile(record).co2_limit is None


def test_network_without_carbon_buses_or_factors_books_no_emissions(
    stats_fixtures: FixtureStore,
) -> None:
    profile = profile_of(stats_fixtures, "model_energy")
    assert profile.atmosphere is None
    assert profile.emission_factors == {}
    assert profile.co2_limit is None


def test_cached_per_record_version(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = stats_fixtures.get("ac_dc_meshed").records[0]
    first = record_profile(path)
    assert record_profile(path) is first
    opens: list[Path] = []
    real = profile_module.record_sql

    def counting(record: Path) -> object:
        opens.append(record)
        return real(record)

    monkeypatch.setattr(profile_module, "record_sql", counting)
    assert record_profile(path) is first
    assert opens == []
    manifest = path / "manifest.json"
    stat = manifest.stat()
    os.utime(manifest, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    again = record_profile(path)
    assert opens == [path]
    assert again is not first
    assert again == first


def test_serialises_as_json(stats_fixtures: FixtureStore) -> None:
    profile = profile_of(stats_fixtures, "multi_period")
    dumped = profile.model_dump(mode="json")
    assert dumped["periods"] == [2030, 2035, 2040]
    assert dumped["bus_carriers"][0]["name"] == "AC"
    assert RecordProfile.model_validate(dumped) == profile


def test_tonne_unit_regex() -> None:
    assert _TONNE_UNIT.match("t_co2")
    assert _TONNE_UNIT.match("Mt")
    assert _TONNE_UNIT.match("t")
    assert not _TONNE_UNIT.match("MWh")
    assert not _TONNE_UNIT.match("MW")
    assert not _TONNE_UNIT.match("MWh_th")


def _classified(record: Path, sectors: dict[str, tuple[str, float]]) -> None:
    write_annotation(
        record,
        SECTORS_ANNOTATION,
        {
            "format": SECTORS_FORMAT,
            "sectors": {
                name: {"sector": sector, "confidence": confidence}
                for name, (sector, confidence) in sectors.items()
            },
        },
    )


def test_a_classification_overrides_the_name_rules(tmp_path: Path) -> None:
    record = tmp_path / "classified"
    write_network_record(example_network("ac_dc_meshed"), record)
    before = record_profile(record)
    assert bus_carrier(before, "DC").sector == "Power"
    _classified(
        record,
        {
            "DC": ("Industry", 0.9),
            "AC": ("Other", 0.95),
            "wind": ("Power", 0.3),
            "gas": ("Fuels", 0.8),
        },
    )
    profile = record_profile(record)
    assert profile is not before
    assert profile.classified
    assert bus_carrier(profile, "DC").sector == "Industry"
    # Other reads as no sector, as an unmatched name does
    assert bus_carrier(profile, "AC").sector is None
    assert profile.sectors == ("Industry",)
    assert profile.carrier_sectors == {
        "DC": "Industry",
        "AC": "Other",
        "wind": "Power",
        "gas": "Fuels",
    }
    assert profile.unsure == ("wind",)


def test_a_classification_of_another_format_or_shape_is_ignored(
    tmp_path: Path,
) -> None:
    record = tmp_path / "odd"
    write_network_record(example_network("ac_dc_meshed"), record)
    write_annotation(record, SECTORS_ANNOTATION, {"format": 2, "sectors": {}})
    assert not record_profile(record).classified
    write_annotation(
        record,
        SECTORS_ANNOTATION,
        {
            "format": SECTORS_FORMAT,
            "sectors": {"AC": {"sector": "Widgets", "confidence": 1.0}, "DC": "Power"},
        },
    )
    profile = record_profile(record)
    assert profile.classified
    # a sector outside the options and a malformed entry are dropped, the rules stay
    assert profile.carrier_sectors == {}
    assert bus_carrier(profile, "AC").sector == "Power"
