"""The engine against pypsa's `n.statistics`, one case at a time."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.services.statistics.engine import compute_statistics
from pypsa_app.backend.services.statistics.query import (
    StatisticsQuery,
    StatisticsQueryError,
)
from tests.statistics.cases import CASES, Case
from tests.statistics.divergences import registered
from tests.statistics.oracle import parity_failure, pypsa_statistics

if TYPE_CHECKING:
    from tests.statistics.fixtures import FixtureStore


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_parity(case: Case, stats_fixtures: FixtureStore) -> None:
    fixture = stats_fixtures.get(case.fixture)
    options = case.query(fixture)
    if registered(case.metric, case.fixture, options) is not None:
        pytest.skip("registered divergence, held by test_divergences")
    query = StatisticsQuery(metric=case.metric, networks=fixture.networks, **options)
    try:
        expected = pypsa_statistics(query, fixture)
    except Exception:  # noqa: BLE001 - pypsa raising is the expectation, below
        with pytest.raises(StatisticsQueryError):
            compute_statistics(query, fixture.records)
        return
    ours = compute_statistics(query, fixture.records)
    failure = parity_failure(ours, expected)
    assert failure is None, failure
