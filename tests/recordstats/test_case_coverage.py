"""The case table covers every metric against every grouper.

Reads the case ids and the divergence registry only, so it needs no solved
fixture and runs unmarked.
"""

from __future__ import annotations

from recordstats.engine import METRICS
from recordstats.groupers import GROUPERS
from tests.recordstats.cases import CASES, PAIR_FIXTURES, PROFILES
from tests.recordstats.divergences import DIVERGENCES, stand_in
from tests.recordstats.fixtures import ALL_FIXTURES, SMALL_FIXTURES

# (metric, fixture, grouper) pairs deliberately left out, each with its reason.
EXCLUDED_PAIRS: dict[tuple[str, str, str], str] = {}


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
        note(case.metric, case.fixture, case.query(stand_in(case.fixture)))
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


def test_every_metric_pair_runs_on_the_pair_fixtures() -> None:
    """`[g, "carrier"]` for every non-carrier grouper, per pair fixture.

    A registered divergence stands in; `EXCLUDED_PAIRS` names any other gap.
    """
    covered: set[tuple[str, str, str]] = set()
    entries = [(c.metric, c.fixture, c.query(stand_in(c.fixture))) for c in CASES]
    entries += [(d.metric, d.fixture, d.query) for d in DIVERGENCES]
    for metric, fixture, query in entries:
        groupby = query.get("groupby")
        if isinstance(groupby, list) and len(groupby) == 2 and groupby[1] == "carrier":
            covered.add((metric, fixture, groupby[0]))

    missing = [
        (metric, fixture, grouper)
        for metric in METRICS
        for fixture in PAIR_FIXTURES
        for grouper in GROUPERS
        if grouper != "carrier"
        and (metric, fixture, grouper) not in covered
        and (metric, fixture, grouper) not in EXCLUDED_PAIRS
    ]
    assert not missing, f"(metric, fixture, grouper) pair uncovered: {missing}"


def test_excluded_pairs_are_reasoned_and_not_covered() -> None:
    covered = {
        (c.metric, c.fixture, g)
        for c in CASES
        for g in [(c.query(stand_in(c.fixture)).get("groupby") or [None])[0]]
        if len(c.query(stand_in(c.fixture)).get("groupby") or []) == 2
    }
    assert all(reason.strip() for reason in EXCLUDED_PAIRS.values())
    assert covered.isdisjoint(EXCLUDED_PAIRS)
