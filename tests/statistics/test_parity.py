"""The engine against pypsa's `n.statistics`, one case at a time."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from recordstats.engine import compute_statistics
from recordstats.errors import StatisticsQueryError
from recordstats.query import StatisticsQuery
from recordstats.vocabulary import StatisticsFilters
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
    try:
        query = StatisticsQuery(
            metric=case.metric, networks=fixture.networks, **options
        )
    except StatisticsQueryError:
        # Refused at construction: pypsa must refuse the same request. The
        # unvalidated query only carries the options over to pypsa's kwargs.
        # The filters are validated alone, so they reach pypsa as a model: an
        # AttributeError on a raw dict would otherwise pass for a refusal.
        shaped = dict(options)
        if "filters" in shaped:
            shaped["filters"] = StatisticsFilters.model_validate(shaped["filters"])
        raw = StatisticsQuery.model_construct(
            metric=case.metric, networks=fixture.networks, **shaped
        )
        with pytest.raises(Exception):  # noqa: PT011 - any pypsa refusal agrees
            pypsa_statistics(raw, fixture)
        return
    try:
        expected = pypsa_statistics(query, fixture)
    except Exception:  # noqa: BLE001 - pypsa raising is the expectation, below
        with pytest.raises(StatisticsQueryError):
            compute_statistics(query, fixture.records)
        return
    ours = compute_statistics(query, fixture.records)
    failure = parity_failure(ours, expected)
    assert failure is None, failure
