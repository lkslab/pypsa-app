"""The component table endpoint: one page of a component's static attributes.

Asserted through HTTP, because the page is a read of the stored record and the
route is the only thing that knows how to ask for one. The network is written
as a record directly rather than uploaded, so a slow import flow does not sit
between the assertion and what it is about.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import pandas as pd
import pypsa
import pytest
from datarecord.tools.pypsa import PyPSA
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.project_networks import router as networks_router
from tests.support.networks import RecordedNetwork, solved, write_record_network

if TYPE_CHECKING:
    from pathlib import Path

    import httpx
    from fastapi import APIRouter, FastAPI

BUS_COUNT = 12
DC_BUS_COUNT = 6
GENERATOR_COUNT = 4


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((networks_router, "/projects"),)


@pytest.fixture
def network() -> pypsa.Network:
    """Two component types, one with more rows than a page holds.

    Distinct `v_nom` values, so sorting and paging have something unambiguous
    to say.
    """
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=3, freq="h"))
    n.add("Carrier", ["AC", "DC", "wind"])
    for i in range(BUS_COUNT):
        n.add("Bus", f"b{i:02d}", carrier="AC" if i % 2 == 0 else "DC", v_nom=380 + i)
    n.add(
        "Generator",
        [f"g{i}" for i in range(GENERATOR_COUNT)],
        bus="b00",
        carrier="wind",
        p_nom=[10.0, 20.0, 30.0, 40.0],
    )
    return n


@dataclass(frozen=True)
class Tables:
    """The component endpoint of one network, as the client sees it."""

    client: TestClient
    record: RecordedNetwork

    def get(self, component: str, **params: Any) -> httpx.Response:
        return self.record.get(self.client, f"components/{component}", **params)

    def page(self, component: str, **params: Any) -> dict[str, Any]:
        res = self.get(component, **params)
        assert res.status_code == 200, res.text
        return res.json()


@pytest.fixture
def tables(app: FastAPI, network: pypsa.Network, tmp_path: Path) -> Tables:
    """One network, stored as a record, reachable through the routes."""
    return Tables(TestClient(app), write_record_network(network, tmp_path))


def test_the_default_page_carries_the_whole_table_shape(tables: Tables) -> None:
    body = tables.page("Bus")

    assert body["component"] == "Bus"
    assert body["total"] == BUS_COUNT
    assert body["offset"] == 0
    assert body["limit"] == 100
    assert len(body["index"]) == BUS_COUNT
    assert body["index"][0] == "b00"
    assert all(len(row) == len(body["columns"]) for row in body["data"])
    assert set(body["dtypes"]) == set(body["columns"])
    assert "v_nom" in body["columns"]
    assert body["dtypes"]["v_nom"].startswith("float")


def test_the_name_and_the_records_bookkeeping_are_not_columns(tables: Tables) -> None:
    body = tables.page("Bus")

    # The name is the index, and the rest is how the record files itself.
    assert not {"name", "scenario", "order_key"} & set(body["columns"])


def test_a_missing_record_reads_as_gone_not_as_an_unknown_component(
    tables: Tables,
) -> None:
    shutil.rmtree(tables.record.record_dir)

    res = tables.get("Bus")

    assert res.status_code == 404, res.text
    assert res.json()["detail"] == "Network not found"


def test_a_second_component_type_reads_from_the_same_record(tables: Tables) -> None:
    body = tables.page("Generator")

    assert body["total"] == GENERATOR_COUNT
    assert body["index"] == [f"g{i}" for i in range(GENERATOR_COUNT)]
    assert body["dtypes"]["p_nom_extendable"] == "bool"


def test_offset_and_limit_walk_the_table_without_overlap(tables: Tables) -> None:
    pages = [
        tables.page("Bus", offset=offset, limit=5, sort_by="v_nom")["index"]
        for offset in (0, 5, 10)
    ]

    assert [len(p) for p in pages] == [5, 5, 2]
    walked = [name for one_page in pages for name in one_page]
    assert walked == [f"b{i:02d}" for i in range(BUS_COUNT)]


def test_an_offset_past_the_end_is_an_empty_page_of_a_full_table(
    tables: Tables,
) -> None:
    body = tables.page("Bus", offset=BUS_COUNT + 5)

    assert body["data"] == []
    assert body["index"] == []
    assert body["total"] == BUS_COUNT


def test_sorting_runs_both_ways_on_a_real_column(tables: Tables) -> None:
    ascending = tables.page("Bus", sort_by="v_nom", sort_dir="asc")
    descending = tables.page("Bus", sort_by="v_nom", sort_dir="desc")

    assert ascending["index"] == [f"b{i:02d}" for i in range(BUS_COUNT)]
    assert descending["index"] == list(reversed(ascending["index"]))


def test_sorting_by_a_column_that_is_not_there_changes_nothing(
    tables: Tables,
) -> None:
    unsorted = tables.page("Bus")

    body = tables.page("Bus", sort_by="not_a_column", sort_dir="desc")

    assert body["index"] == unsorted["index"]


def test_search_matches_any_column_whatever_its_case(tables: Tables) -> None:
    lower = tables.page("Bus", search="dc")
    upper = tables.page("Bus", search="DC")

    assert lower["index"] == upper["index"]
    assert len(lower["index"]) == DC_BUS_COUNT
    assert lower["total"] == DC_BUS_COUNT


def test_search_reads_numbers_as_text_too(tables: Tables) -> None:
    body = tables.page("Bus", search="380")

    assert body["index"] == ["b00"]
    assert body["total"] == 1


def test_search_narrows_the_total_it_reports(tables: Tables) -> None:
    body = tables.page("Bus", search="dc", limit=2)

    # The total is the filtered count, not the page and not the whole table.
    assert len(body["index"]) == 2
    assert body["total"] == DC_BUS_COUNT


def test_name_eq_picks_out_the_single_row(tables: Tables) -> None:
    body = tables.page("Bus", name_eq="b07")

    assert body["index"] == ["b07"]
    assert body["total"] == 1
    assert len(body["data"]) == 1


def test_name_eq_on_a_name_no_component_has_is_an_empty_page(tables: Tables) -> None:
    body = tables.page("Bus", name_eq="nothing")

    assert body["index"] == []
    assert body["total"] == 0


def test_reading_a_page_never_builds_the_network(
    tables: Tables, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The table route reads the record through the SQL door, never a full
    `pypsa.Network` build.

    Patches `PyPSA.build` on the tool's class, since `load_network` is imported by
    name and a module patch misses it.
    """

    def _boom(self: object, record: object) -> pypsa.Network:
        msg = f"PyPSA.build should never be called, got {record}"
        raise AssertionError(msg)

    monkeypatch.setattr(type(PyPSA), "build", _boom)

    tables.page("Bus")


def test_a_manifest_without_schema_meta_attributes_is_stale(
    tables: Tables,
) -> None:
    """A manifest without `schema.meta.attributes` is a stale record, a 409."""
    manifest = tables.record.record_dir / "manifest.json"
    body = json.loads(manifest.read_text())
    body["schema"]["meta"].pop("attributes")
    manifest.write_text(json.dumps(body))

    res = tables.get("Bus")

    assert res.status_code == 409, res.text
    assert (
        res.json()["detail"]
        == "the record was written by an older record format and cannot be read"
    )


def test_an_unknown_component_is_a_404(tables: Tables) -> None:
    res = tables.get("Nonesuch")

    assert res.status_code == 404, res.text
    assert "Nonesuch" in res.json()["detail"]


def test_the_table_carries_the_component_description(tables: Tables) -> None:
    assert tables.page("Generator")["description"]


def test_an_input_column_carries_its_unit_description_and_default(
    tables: Tables,
) -> None:
    attributes = tables.page("Generator")["attributes"]

    assert attributes["p_nom"]["unit"] == "MW"
    assert attributes["p_nom"]["description"]
    assert attributes["p_nom"]["default"] == 0.0
    assert set(attributes) <= set(tables.page("Generator")["columns"])


def test_a_solved_tables_output_columns_carry_no_description(
    app: FastAPI, network: pypsa.Network, tmp_path: Path
) -> None:
    network.add("Load", "l0", bus="b00", p_set=5.0)
    network.generators["marginal_cost"] = 1.0
    solved_tables = Tables(
        TestClient(app), write_record_network(solved(network), tmp_path)
    )
    body = solved_tables.page("Generator")

    outputs = [
        entry for name, entry in body["attributes"].items() if name.endswith("_opt")
    ]
    assert all(entry["description"] is None for entry in outputs)
    assert all(entry["unit"] for entry in outputs)
