"""The fork's `geothermal industry heat` link, a converter from a region's
geothermal heat surface bus into its industrial process heat band, on the
results charts: it is industry by its product while the `geothermal heat`
bus carrier it draws from stays heat."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.services.charts.catalogue import PLOTS
from pypsa_app.backend.services.charts.profile import record_profile
from pypsa_app.backend.services.charts.registry import render_definition
from pypsa_app.backend.services.charts.sectors import sector_of
from tests.charts.helpers import render_spec
from tests.helpers.networks import geothermal_industry_network

if TYPE_CHECKING:
    from pathlib import Path

    import pypsa

GEOTHERMAL = "geothermal industry heat"
BAND = "heat100-200 industry"
LINK = "N0 geothermal industry heat 100-200"
WELLS = ("N0 enhanced geothermal 0", "N0 enhanced geothermal 1")


@pytest.fixture(scope="module")
def network() -> pypsa.Network:
    return geothermal_industry_network()


@pytest.fixture(scope="module")
def record(network: pypsa.Network, tmp_path_factory: pytest.TempPathFactory) -> Path:
    record = tmp_path_factory.mktemp("geothermal") / "n"
    write_network_record(network, record)
    return record


def _render(
    record: Path,
    source: str,
    *,
    form: str | None = None,
    facet: str | None = None,
    **query: Any,
) -> dict[str, Any]:
    return dict(render_spec(source, query, [record], ["n"], form, facet).model_dump())


def _by_sector(spec: dict[str, Any]) -> dict[tuple[str, str], float]:
    """A sector-faceted balance's values summed over time, by (sector, carrier)."""
    columns = spec["data"]["columns"]
    out: dict[tuple[str, str], float] = {}
    for row in spec["data"]["rows"]:
        key = (row[columns.index("sector")], row[columns.index("carrier")])
        out[key] = out.get(key, 0.0) + float(row[columns.index("value")])
    return out


def _pies(spec: dict[str, Any]) -> dict[str, dict[str, float]]:
    return {
        s["name"]: {d["name"]: d["value"] for d in s["data"]}
        for s in spec["option"]["series"]
        if s["type"] == "pie"
    }


def test_the_fixture_builds_and_runs_every_link(network: pypsa.Network) -> None:
    assert (network.links["p_nom_opt"] > 0).all()
    assert (network.links_t["p0"].sum() > 0).all()
    link = network.links.loc[LINK]
    assert link["carrier"] == GEOTHERMAL
    assert (link["bus0"], link["bus1"]) == ("N0 geothermal heat surface", f"N0 {BAND}")
    assert network.carriers.loc[GEOTHERMAL, "color"] == "#c46a8a"
    # the link crosses from a heat bus carrier into an industry one
    ends = network.buses.loc[[link["bus0"], link["bus1"]], "carrier"]
    assert [sector_of(c) for c in ends] == ["Heat", "Industry"]
    assert sector_of(GEOTHERMAL) == "Industry"


def test_sankey_draws_the_link_from_geothermal_heat_into_the_band(
    record: Path, network: pypsa.Network
) -> None:
    spec = _render(record, "sankey")
    series = spec["option"]["series"][0]
    nodes = {n["name"]: n for n in series["data"]}
    edges = {(e["source"], e["target"]): e for e in series["links"]}
    # the link is a node of its own between the geothermal heat bus and the
    # band: the surface bus feeds the ORC too and the band takes gas and the
    # heat pump too, so merge_chains folds neither step away
    assert GEOTHERMAL in nodes
    assert not any(GEOTHERMAL in n.get("members", []) for n in nodes.values())
    into_band = edges[GEOTHERMAL, BAND]
    assert into_band["colorKey"] == {"dimension": "carrier", "value": GEOTHERMAL}
    assert into_band["value"] == pytest.approx(
        -float(network.links_t["p1"][LINK].sum()), rel=1e-9
    )
    assert edges["geothermal heat", GEOTHERMAL]["value"] == pytest.approx(
        float(network.links_t["p0"][LINK].sum()), rel=1e-9
    )
    # the wells carry the bus carrier's own name: they are the bus, not drawn
    names = set(nodes)
    assert not any(w in names for w in WELLS)
    assert "geothermal heat" in names
    assert spec["carriers"][GEOTHERMAL]["color"] == "#c46a8a"


def test_cost_treemap_places_the_link_under_industry(
    record: Path, network: pypsa.Network
) -> None:
    spec = _render(record, "cost_treemap")
    [series] = spec["option"]["series"]
    groups = {
        g["name"]: {c["name"]: c["value"] for c in g["children"]}
        for g in series["data"]
    }
    link = network.links.loc[LINK]
    assert groups["Industry"][GEOTHERMAL] == pytest.approx(
        float(link["capital_cost"] * link["p_nom_opt"]), rel=1e-9
    )
    assert GEOTHERMAL not in groups["Heat"]
    # the wells and the supply, named like the bus carrier, stay heat
    assert "geothermal heat" in groups["Heat"]
    rows = {(r[0], r[1]): r[2] for r in spec["data"]["rows"]}
    assert ("Industry", GEOTHERMAL) in rows
    assert ("Heat", GEOTHERMAL) not in rows


def test_the_horizon_balance_shows_the_geothermal_supply_in_the_industry_panel(
    record: Path, network: pypsa.Network
) -> None:
    plot = next(p for p in PLOTS if p.slug == "05-energy-balance-horizon")
    profile = record_profile(record)
    assert plot.applies(profile) is None
    definition = plot.definition(profile, "n")
    assert definition.facet == "sector"
    spec = dict(render_definition(definition, [record], ["n"]).model_dump())
    titles = [t["text"] for t in spec["option"]["title"]]
    assert "Industry" in titles
    by_sector = _by_sector(spec)
    assert by_sector["Industry", GEOTHERMAL] == pytest.approx(
        -float(network.links_t["p1"][LINK].sum()), rel=1e-9
    )
    assert by_sector["Industry", GEOTHERMAL] > 0
    assert by_sector["Industry", BAND] < 0
    # the geothermal heat buses serve no load, so the plot draws no Heat panel
    assert ("Heat", GEOTHERMAL) not in by_sector


def test_a_sector_facet_books_the_withdrawal_to_heat(
    record: Path, network: pypsa.Network
) -> None:
    spec = _render(
        record,
        "statistics",
        form="area",
        facet="sector",
        metric="energy_balance",
        groupby=["carrier", "bus_carrier"],
        groupby_time="none",
    )
    by_sector = _by_sector(spec)
    assert by_sector["Heat", GEOTHERMAL] == pytest.approx(
        -float(network.links_t["p0"][LINK].sum()), rel=1e-9
    )
    assert by_sector["Heat", GEOTHERMAL] < 0 < by_sector["Industry", GEOTHERMAL]


def test_capacity_by_region_slices_the_link_at_its_site(
    record: Path, network: pypsa.Network
) -> None:
    every = _render(record, "capacity_map", metric="optimal_capacity", sector=["all"])
    pies = _pies(every)
    assert set(pies) == {"N0"}
    rating = float(network.links.loc[LINK, "p_nom_opt"])
    # a converter within the site, crossing from Heat into Industry, rated
    # at its input beside the wind and the other converters
    assert pies["N0"][GEOTHERMAL] == pytest.approx(rating, rel=1e-9)
    assert pies["N0"]["onwind"] == pytest.approx(11.5)
    assert "geothermal organic rankine cycle" in pies["N0"]
    assert f"{BAND} industrial heat pump high temperature" in pies["N0"]
    industry = _render(
        record, "capacity_map", metric="optimal_capacity", sector=["Industry"]
    )
    assert set(_pies(industry)["N0"]) == {
        GEOTHERMAL,
        f"{BAND} industrial heat pump high temperature",
    }
    assert _pies(industry)["N0"][GEOTHERMAL] == pytest.approx(rating, rel=1e-9)
    # the wells bring heat from the model-wide bus to the surface bus, both
    # geothermal heat: a branch between the hub and the site, never a slice
    for spec in (every, industry):
        slices = {c for p in _pies(spec).values() for c in p}
        assert not slices & {*WELLS, "geothermal heat"}
    power = _render(record, "capacity_map", metric="optimal_capacity")
    assert _pies(power) == {"N0": {"onwind": 11.5}}
