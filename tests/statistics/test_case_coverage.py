"""The case table covers every metric against every grouper.

Reads the case ids and the divergence registry only, so it needs no solved
fixture and runs unmarked.
"""

from __future__ import annotations

from recordstats.engine import METRICS
from recordstats.groupers import GROUPERS
from tests.statistics.cases import CASES, PROFILES
from tests.statistics.divergences import DIVERGENCES, _stand_in
from tests.statistics.fixtures import ALL_FIXTURES, SMALL_FIXTURES


def _groupers_of(query: dict) -> list[str]:
    groupby = query.get("groupby")
    return list(groupby) if isinstance(groupby, list) else []


def test_profiles_cover_exactly_the_engine_metrics() -> None:
    assert set(METRICS) - set(PROFILES) == set(), "metric without a profile"
    assert set(PROFILES) - set(METRICS) == set(), "profile of an unknown metric"


def test_every_metric_grouper_pair_runs_on_every_small_fixture() -> None:
    # (metric, fixture) -> the groupers a single-grouper case covers, and
    # whether `groupby=False` is covered; a registered divergence stands in.
    covered: set[tuple[str, str, str | None]] = set()
    stand_ins = [(d.metric, d.fixture, d.query) for d in DIVERGENCES]

    def note(metric: str, fixture: str, query: dict) -> None:
        groupby = query.get("groupby")
        if groupby is False:
            covered.add((metric, fixture, None))
        elif isinstance(groupby, list) and len(groupby) == 1:
            covered.add((metric, fixture, groupby[0]))

    for case in CASES:
        note(case.metric, case.fixture, case.query(_stand_in(case.fixture)))
    for metric, fixture, query in stand_ins:
        note(metric, fixture, query)

    missing = [
        (metric, fixture, grouper)
        for metric in METRICS
        for fixture in SMALL_FIXTURES
        for grouper in (*GROUPERS, None)
        if (metric, fixture, grouper) not in covered
    ]
    assert not missing, f"(metric, fixture, grouper|None=False) uncovered: {missing}"


def test_divergences_name_things_that_exist() -> None:
    for d in DIVERGENCES:
        assert d.metric in METRICS, d.slug
        assert d.fixture in ALL_FIXTURES, d.slug
        unknown = set(_groupers_of(d.query)) - set(GROUPERS)
        assert not unknown, f"{d.slug} names unknown groupers {unknown}"
