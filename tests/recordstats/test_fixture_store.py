"""The FixtureStore computes each (fixture, query) once per session."""

from __future__ import annotations

from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from recordstats.query import StatisticsQuery
from tests.recordstats import fixtures
from tests.recordstats.cases import CASES, case_params
from tests.recordstats.conftest import require_stats_group
from tests.recordstats.fixtures import FixtureStore, group_of

if TYPE_CHECKING:
    from collections.abc import Iterator

    import pandas as pd

    from tests.recordstats.fixtures import Fixture


def _query(fixture: Fixture, **options: Any) -> StatisticsQuery:
    return StatisticsQuery(metric="supply", networks=fixture.networks, **options)


@pytest.fixture(scope="module")
def store(tmp_path_factory: pytest.TempPathFactory) -> Iterator[FixtureStore]:
    """A store of this module's, where each test asks a query no other one does."""
    own = FixtureStore(tmp_path_factory.mktemp("fixture-store"))
    yield own
    own.close()


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[StatisticsQuery]:
    """Every query the store hands to `pypsa_statistics`."""
    seen: list[StatisticsQuery] = []
    real = fixtures.pypsa_statistics

    def counting(query: StatisticsQuery, fixture: Fixture) -> pd.DataFrame:
        seen.append(query)
        return real(query, fixture)

    monkeypatch.setattr(fixtures, "pypsa_statistics", counting)
    return seen


def test_compute_returns_the_same_frame_for_an_equal_query(
    store: FixtureStore,
) -> None:
    fixture = store.get("empty_ports")
    first = store.compute(_query(fixture), fixture)
    assert store.compute(_query(fixture), fixture) is first


def test_oracle_runs_pypsa_once_per_query(
    store: FixtureStore, calls: list[StatisticsQuery]
) -> None:
    fixture = store.get("empty_ports")
    query = _query(fixture, groupby=["carrier"])
    first = store.oracle(query, fixture)
    assert store.oracle(_query(fixture, groupby=["carrier"]), fixture) is first
    assert len(calls) == 1


def test_oracle_keys_on_the_whole_query(
    store: FixtureStore, calls: list[StatisticsQuery]
) -> None:
    fixture = store.get("empty_ports")
    store.oracle(_query(fixture, groupby=["bus"]), fixture)
    filtered = _query(fixture, groupby=["bus"], filters={"components": ["Generator"]})
    store.oracle(filtered, fixture)
    assert len(calls) == 2


def test_oracle_raises_again_instead_of_caching_an_error(
    store: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = store.get("empty_ports")
    raised: list[int] = []

    def refusing(query: StatisticsQuery, fixture: Fixture) -> pd.DataFrame:
        raised.append(1)
        msg = "pypsa refuses"
        raise ValueError(msg)

    monkeypatch.setattr(fixtures, "pypsa_statistics", refusing)
    query = _query(fixture, groupby=["carrier", "bus"])
    for _ in range(2):
        with pytest.raises(ValueError, match="pypsa refuses"):
            store.oracle(query, fixture)
    assert len(raised) == 2


def _stub(nodeid: str, *marks: pytest.MarkDecorator) -> SimpleNamespace:
    """The parts of a pytest item the group guard reads."""
    return SimpleNamespace(
        nodeid=nodeid,
        fixturenames=["stats_fixtures"],
        iter_markers=lambda name: [m.mark for m in marks if m.mark.name == name],
    )


def test_the_guard_passes_an_item_in_one_group() -> None:
    require_stats_group([_stub("t.py::grouped", group_of("ac_dc_meshed"))])


def test_the_guard_names_an_ungrouped_item() -> None:
    with pytest.raises(pytest.UsageError, match=r"t\.py::loose"):
        require_stats_group([_stub("t.py::loose")])


def test_the_guard_names_an_item_in_two_groups() -> None:
    item = _stub("t.py::split", group_of("ac_dc_meshed"), group_of("scigrid_de"))
    with pytest.raises(pytest.UsageError, match=r"t\.py::split"):
        require_stats_group([item])


def test_the_guard_ignores_an_item_without_the_store() -> None:
    item = _stub("t.py::plain")
    item.fixturenames = []
    require_stats_group([item])


def test_case_params_keep_the_case_ids_in_their_fixture_groups() -> None:
    params = case_params()
    assert [p.id for p in params] == [c.id for c in CASES]
    for param, case in zip(params, CASES, strict=True):
        assert group_of(case.fixture).mark in [m.mark for m in param.marks]
