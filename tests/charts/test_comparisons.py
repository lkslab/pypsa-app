"""The comparison catalogue: when each comparison applies to a set, and the
definition it draws there, read off the members' profiles alone."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.schemas.charts import CompareQuery
from pypsa_app.backend.services.charts.comparisons import (
    COMPARE_PLOTS,
    NO_EMISSIONS,
    TOO_FEW,
    TOO_MANY,
    UNSOLVED,
    comparisons,
    order_networks,
)
from pypsa_app.backend.services.charts.definition import FORMS
from pypsa_app.backend.services.charts.profile import RecordProfile, record_profile

if TYPE_CHECKING:
    from tests.statistics.fixtures import FixtureStore


@pytest.fixture(scope="module")
def profiles(stats_fixtures: FixtureStore) -> list[RecordProfile]:
    return [record_profile(r) for r in stats_fixtures.get("scenarios").records]


def test_catalogue_numbers_slugs_and_forms() -> None:
    assert [p.number for p in COMPARE_PLOTS] == list(range(1, len(COMPARE_PLOTS) + 1))
    assert all(p.slug.startswith(f"c{p.number:02d}-") for p in COMPARE_PLOTS)
    assert all(p.form in FORMS["compare"] for p in COMPARE_PLOTS)
    assert len({p.slug for p in COMPARE_PLOTS}) == len(COMPARE_PLOTS)


def test_every_plot_applies_to_the_sector_scenarios(
    profiles: list[RecordProfile],
) -> None:
    ids = [f"n{i}" for i in range(len(profiles))]
    entries = comparisons(profiles, ids)
    skipped = {e.plot.slug: e.skipped for e in entries if e.skipped}
    assert skipped == {}
    for entry in entries:
        assert entry.definition is not None
        assert entry.definition.source == "compare"
        assert entry.definition.networks == ids
        CompareQuery.model_validate(entry.definition.query)


def test_common_reasons(profiles: list[RecordProfile]) -> None:
    assert {e.skipped for e in comparisons(profiles[:1], ["a"])} == {TOO_FEW}
    many = profiles + profiles[:3]
    assert {e.skipped for e in comparisons(many, [f"n{i}" for i in range(13)])} == {
        TOO_MANY
    }
    unsolved = profiles[0].model_copy(update={"solved": False})
    assert {e.skipped for e in comparisons([unsolved, profiles[1]], ["a", "b"])} == {
        UNSOLVED
    }


def test_emissions_need_every_network_to_book_them(
    profiles: list[RecordProfile],
) -> None:
    silent = profiles[1].model_copy(update={"atmosphere": None, "emission_factors": {}})
    entries = {e.plot.slug: e for e in comparisons([profiles[0], silent], ["a", "b"])}
    assert entries["c04-emissions-by-sector"].skipped == NO_EMISSIONS
    assert entries["c02-system-cost-by-sector"].skipped is None


def test_horizons_order_a_pathway(profiles: list[RecordProfile]) -> None:
    years = [
        profiles[i].model_copy(update={"horizon": h})
        for i, h in enumerate((2050, 2030, 2040))
    ]
    assert order_networks(years, ["a", "b", "c"]) == [1, 2, 0]
    same = [p.model_copy(update={"horizon": 2030}) for p in profiles[:3]]
    assert order_networks(same, ["a", "b", "c"]) == [0, 1, 2]
