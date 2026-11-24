"""The compare catalogue is pure: members go in and entries come out."""

from __future__ import annotations

import pytest

from pypsa_app.backend.schemas.charts import CompareChart
from pypsa_app.backend.services.charts.compare_catalogue import (
    COMPARE_ENTRIES,
    ComparedMember,
    compare_catalogue,
)
from tests.support.catalogue import bus, make

SLUGS = [
    "scorecard",
    "total-system-cost",
    "system-cost-change",
    "emissions-by-sector",
    "power-capacity-mix",
    "electricity-generation-mix",
    "storage-capacity",
    "mean-prices",
]


def member(
    name: str, scenario: str | None = None, horizon: str | None = None, **over
) -> ComparedMember:
    over.setdefault("storage_carriers", ["battery"])
    return ComparedMember(
        id=f"runs/{name}.nc",
        label=name.upper(),
        scenario=scenario,
        horizon=horizon,
        profile=make(**over),
    )


def pair() -> list[ComparedMember]:
    return [member("a"), member("b")]


def by_slug(members):
    return {e.slug: e for e in compare_catalogue(members)}


def test_the_eight_slugs_in_order() -> None:
    assert [e.slug for e in COMPARE_ENTRIES] == SLUGS
    assert [e.slug for e in compare_catalogue(pair())] == SLUGS


def test_members_and_labels_are_bound() -> None:
    entries = compare_catalogue(pair())
    for entry in entries:
        assert entry.skipped is None
        assert entry.definition.networks == ["runs/a.nc", "runs/b.nc"]
        assert entry.definition.labels == {"runs/a.nc": "A", "runs/b.nc": "B"}


def test_definitions_follow_the_spec() -> None:
    e = by_slug(pair())
    assert e["total-system-cost"].definition.query.by == "cost_type"
    assert e["system-cost-change"].definition.form == "delta"
    gen = e["electricity-generation-mix"].definition
    assert gen.query.relative == "share"
    assert gen.query.bus_carrier == "AC"
    assert e["storage-capacity"].definition.query.storage is True
    assert e["mean-prices"].definition.form == "dots"
    assert e["mean-prices"].definition.query.bus_carrier == ["AC"]
    assert e["scorecard"].definition.facet is None


def test_mixed_scenarios_and_horizons_facet_horizon_major() -> None:
    members = [
        member("a", "x", "2050"),
        member("b", "x", "2030"),
        member("c", "y", "2050"),
        member("d", "y", "2030"),
    ]
    e = by_slug(members)
    order = ["runs/b.nc", "runs/d.nc", "runs/a.nc", "runs/c.nc"]
    for slug in SLUGS:
        assert e[slug].definition.networks == order
    for slug in ("total-system-cost", "system-cost-change", "emissions-by-sector"):
        assert e[slug].definition.facet == "horizon"
    for slug in ("scorecard", "mean-prices"):
        assert e[slug].definition.facet is None


def test_only_one_axis_varying_keeps_order_and_facet() -> None:
    e = by_slug([member("a", "x", "2050"), member("b", "y", "2050")])
    assert e["total-system-cost"].definition.facet is None
    assert e["total-system-cost"].definition.networks == ["runs/a.nc", "runs/b.nc"]


@pytest.mark.parametrize(
    ("slug", "over", "reason"),
    [
        ("emissions-by-sector", {"emission_factors": {}}, "NO_EMISSIONS"),
        ("power-capacity-mix", {"bus_carriers": []}, "NO_ELECTRICITY"),
        ("electricity-generation-mix", {"bus_carriers": []}, "NO_ELECTRICITY"),
        ("storage-capacity", {"storage_carriers": []}, "NO_STORAGE"),
        (
            "mean-prices",
            {"bus_carriers": [bus("AC", load=0.0)]},
            "NO_LOAD",
        ),
    ],
)
def test_skip_rules(slug, over, reason) -> None:
    e = by_slug([member("a", **over), member("b", **over)])
    assert e[slug].skipped == reason
    assert e[slug].definition is None


def test_one_member_lacking_blocks_the_shared_rules() -> None:
    e = by_slug([member("a"), member("b", bus_carriers=[])])
    assert e["power-capacity-mix"].skipped == "NO_ELECTRICITY"
    assert e["mean-prices"].skipped == "NO_LOAD"
    e = by_slug([member("a", storage_carriers=[]), member("b")])
    assert e["storage-capacity"].skipped is None


def test_emissions_accepts_an_atmosphere() -> None:
    over = {"emission_factors": {}, "atmosphere": "co2"}
    assert (
        by_slug([member("a", **over), member("b", **over)])[
            "emissions-by-sector"
        ].skipped
        is None
    )


def test_mean_prices_takes_the_common_loaded_carriers_in_first_order() -> None:
    a = member("a", bus_carriers=[bus("AC"), bus("H2"), bus("heat")])
    b = member("b", bus_carriers=[bus("heat"), bus("AC"), bus("gas", mass=True)])
    query = by_slug([a, b])["mean-prices"].definition.query
    assert query.bus_carrier == ["AC", "heat"]


@pytest.mark.parametrize(
    ("members", "reason"),
    [
        ([member("a")], "FEW_MEMBERS"),
        ([member(f"m{i}") for i in range(13)], "TOO_MANY_MEMBERS"),
        ([member("a"), member("b", solved=False)], "UNSOLVED"),
        ([member("a"), member("b", stochastic=True)], "STOCHASTIC"),
        ([member("a", stochastic=True), member("b", solved=False)], "UNSOLVED"),
    ],
)
def test_whole_catalogue_skips(members, reason) -> None:
    entries = compare_catalogue(members)
    assert [e.slug for e in entries] == SLUGS
    assert {e.skipped for e in entries} == {reason}


def test_every_drawn_definition_validates() -> None:
    members = [member("a", "x", "2030"), member("b", "y", "2050")]
    for entry in compare_catalogue(members):
        assert entry.definition is not None
        CompareChart.model_validate(entry.definition.model_dump())
