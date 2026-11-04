"""Every registered divergence is real, documented and still current."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from recordstats.query import StatisticsQuery
from tests.recordstats.cases import CASES
from tests.recordstats.divergences import (
    _ISSUES,
    DIVERGENCES,
    Divergence,
    divergence_params,
    registered,
)
from tests.recordstats.oracle import parity_failure

if TYPE_CHECKING:
    from tests.recordstats.fixtures import FixtureStore


def test_slugs_are_unique() -> None:
    slugs = [d.slug for d in DIVERGENCES]
    assert len(slugs) == len(set(slugs))


def test_every_entry_names_its_fork_issue() -> None:
    for entry in DIVERGENCES:
        assert isinstance(entry.issue, int), entry.slug
        assert entry.issue > 0, entry.slug
    assert len(set(_ISSUES.values())) == len(_ISSUES)
    assert {entry.issue for entry in DIVERGENCES} == set(_ISSUES.values())


@pytest.mark.parametrize("entry", divergence_params(heavy=False))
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


@pytest.mark.parametrize("entry", divergence_params(heavy=True))
def test_engine_value_is_documented(
    entry: Divergence, stats_fixtures: FixtureStore
) -> None:
    fixture = stats_fixtures.get(entry.fixture)
    query = StatisticsQuery(
        metric=entry.metric, networks=fixture.networks, **entry.query
    )
    entry.documented(stats_fixtures.compute(query, fixture), fixture)


@pytest.mark.parametrize("entry", divergence_params(heavy=True))
def test_pypsa_still_differs(entry: Divergence, stats_fixtures: FixtureStore) -> None:
    """Fails once pypsa answers the query and agrees, so the entry can go."""
    fixture = stats_fixtures.get(entry.fixture)
    query = StatisticsQuery(
        metric=entry.metric, networks=fixture.networks, **entry.query
    )
    try:
        expected = stats_fixtures.oracle(query, fixture)
    except Exception:  # noqa: BLE001 - pypsa still raising is what the entry records
        return
    ours = stats_fixtures.compute(query, fixture)
    assert parity_failure(ours, expected) is not None, (
        f"pypsa now agrees on {entry.slug}; drop the divergence"
    )
