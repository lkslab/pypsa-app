"""The record profile over the fixture store, and its per-version cache."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from pypsa_app.backend.services.charts.profile import (
    network_catalogue,
    record_profile,
)
from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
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


def test_profile_facts(stats_fixtures: FixtureStore) -> None:
    member = stats_fixtures.get("carbon_management").members[0]
    profile = record_profile(member.record)
    assert profile.bus_count == profile.components["Bus"]
    assert profile.horizon is not None
    assert profile.electricity is not None
    catalogue = network_catalogue(member.record, member.id)
    assert catalogue.profile == profile
    assert len(catalogue.entries) == 8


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
