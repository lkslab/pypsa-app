"""Every registered divergence is real, documented and still current."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.services.statistics.engine import compute_statistics
from pypsa_app.backend.services.statistics.query import StatisticsQuery
from tests.statistics.cases import CASES
from tests.statistics.divergences import _ISSUES, DIVERGENCES, Divergence, registered
from tests.statistics.oracle import parity_failure, pypsa_statistics

if TYPE_CHECKING:
    from tests.statistics.fixtures import FixtureStore


def test_slugs_are_unique() -> None:
    slugs = [d.slug for d in DIVERGENCES]
    assert len(slugs) == len(set(slugs))


def test_every_entry_names_its_fork_issue() -> None:
    for entry in DIVERGENCES:
        assert isinstance(entry.issue, int), entry.slug
        assert entry.issue > 0, entry.slug
    assert len(set(_ISSUES.values())) == len(_ISSUES)
    assert {entry.issue for entry in DIVERGENCES} == set(_ISSUES.values())


@pytest.mark.parametrize("entry", DIVERGENCES, ids=lambda d: d.slug)
def test_entry_matches_a_parity_case(
    entry: Divergence, stats_fixtures: FixtureStore
) -> None:
    """Parity skips exactly the registered triples, each of which is a real case."""
    fixture = stats_fixtures.get(entry.fixture)
    hits = [
        c
        for c in CASES
        if (c.metric, c.fixture) == (entry.metric, entry.fixture)
        and c.query(fixture) == entry.query
    ]
    assert len(hits) == 1
    assert registered(entry.metric, entry.fixture, entry.query) is entry


@pytest.mark.parametrize("entry", DIVERGENCES, ids=lambda d: d.slug)
def test_engine_value_is_documented(
    entry: Divergence, stats_fixtures: FixtureStore
) -> None:
    fixture = stats_fixtures.get(entry.fixture)
    query = StatisticsQuery(
        metric=entry.metric, networks=fixture.networks, **entry.query
    )
    entry.documented(compute_statistics(query, fixture.records), fixture)


@pytest.mark.parametrize("entry", DIVERGENCES, ids=lambda d: d.slug)
def test_pypsa_still_differs(entry: Divergence, stats_fixtures: FixtureStore) -> None:
    """Fails once pypsa answers the query and agrees, so the entry can go."""
    fixture = stats_fixtures.get(entry.fixture)
    query = StatisticsQuery(
        metric=entry.metric, networks=fixture.networks, **entry.query
    )
    try:
        expected = pypsa_statistics(query, fixture)
    except Exception:  # noqa: BLE001 - pypsa still raising is what the entry records
        return
    ours = compute_statistics(query, fixture.records)
    assert parity_failure(ours, expected) is not None, (
        f"pypsa now agrees on {entry.slug}; drop the divergence"
    )
