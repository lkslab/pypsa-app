"""The record profile over the fixture store, and its per-version cache."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.services.charts.catalogue import catalogue
from pypsa_app.backend.services.charts.profile import (
    network_catalogue,
    record_profile,
)
from pypsa_app.backend.services.charts.registry import render_definition
from pypsa_app.backend.workdir.record import write_network_record
from tests.backend.services.charts.helpers import bound_over
from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
    from pathlib import Path

    from tests.recordstats.fixtures import FixtureStore

_MANIFEST = "manifest.json"

pytestmark = group_of("carbon_management")


def test_co2_store_is_not_storage(stats_fixtures: FixtureStore) -> None:
    member = stats_fixtures.get("carbon_management").members[0]
    profile = record_profile(member.record)
    assert profile.atmosphere is not None
    assert profile.solved
    mass = [b for b in profile.bus_carriers if b.mass]
    assert mass
    stores = set(stats_fixtures.reader(member).static("Store", ["carrier"])["carrier"])
    co2_only = {c for c in stores if c not in profile.storage_carriers}
    assert co2_only


def test_only_a_co2_store_skips_storage_dispatch(tmp_path: Path) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Carrier", ["AC", "co2"], unit=["MW", "t_co2"])
    n.add("Bus", "b", carrier="AC")
    n.add("Bus", "atmosphere", carrier="co2", unit="t_co2")
    n.add("Store", "sink", bus="atmosphere", carrier="co2", e_nom=10)
    record = tmp_path / "n.record"
    write_network_record(n, record)
    profile = record_profile(record).model_copy(update={"solved": True})
    assert profile.storage_carriers == []
    skipped = {e.slug: e.skipped for e in catalogue(profile, "n")}
    assert skipped["storage-dispatch"] == "NO_STORAGE"


def test_profile_facts(stats_fixtures: FixtureStore) -> None:
    member = stats_fixtures.get("carbon_management").members[0]
    profile = record_profile(member.record)
    assert profile.bus_count == profile.components["Bus"]
    assert profile.stochastic is False
    assert profile.horizon is not None
    assert profile.electricity is not None
    catalogue = network_catalogue(member.record, member.id)
    assert catalogue.profile == profile
    assert len(catalogue.entries) == 10


def test_cache_follows_the_record_version(stats_fixtures: FixtureStore) -> None:
    member = stats_fixtures.get("carbon_management").members[0]
    first = record_profile(member.record)
    assert record_profile(member.record) is first
    manifest = member.record / _MANIFEST
    stamp = manifest.stat().st_mtime_ns + 1_000_000_000
    os.utime(manifest, ns=(stamp, stamp))
    rebuilt = record_profile(member.record)
    assert rebuilt is not first
    assert rebuilt == first


def test_stochastic_flag(stats_fixtures: FixtureStore) -> None:
    stochastic = stats_fixtures.get("stochastic_network").members[0]
    meshed = stats_fixtures.get("ac_dc_meshed").members[0]
    assert record_profile(stochastic.record).stochastic is True
    assert record_profile(meshed.record).stochastic is False


@pytest.mark.parametrize("sector_load", [False, True])
def test_price_duration_checks_actual_ac_withdrawals(
    tmp_path: Path, *, sector_load: bool
) -> None:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Bus", "grid", carrier="AC")
    n.add("Generator", "supply", bus="grid", p_nom=10, marginal_cost=[0.0, 20.0])
    if sector_load:
        n.add("Bus", "local", carrier="low voltage")
        n.add("Link", "distribution", bus0="grid", bus1="local", p_nom=10)
        n.add("Load", "demand", bus="local", p_set=1)
    assert n.optimize(solver_name="highs", log_to_console=False) == ("ok", "optimal")
    record = tmp_path / "n.record"
    write_network_record(n, record)

    result = network_catalogue(record, "n")
    entry = next(e for e in result.entries if e.slug == "price-duration")
    if not sector_load:
        assert entry.definition is None
        assert entry.skipped == "NO_LOAD"
        return
    assert entry.definition is not None
    payload = render_definition(entry.definition, bound_over("records", {"n": record}))
    data = payload.model_dump()["data"]
    value = data["columns"].index("value")
    assert sorted(row[value] for row in data["rows"]) == [0.0, 20.0]
