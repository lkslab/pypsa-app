"""The record layout, read back through `open_record`.

Each test writes a network to a record and reads it through the stable SQL views,
the contract every consumer relies on.
"""

from __future__ import annotations

import gc
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pandas as pd
import pypsa
import pytest

from recordstats.cache import open_record
from recordstats.errors import CorruptRecordError, StaleRecordError
from recordstats.record import (
    load_network,
    open_datarecord,
    port_columns,
    pypsa_name,
    record_name,
)
from recordstats.views import LONG_COLUMNS
from tests.recordstats.networks import (
    dispatch_network,
    solved,
    write_record_dir,
)

if TYPE_CHECKING:
    from collections.abc import Callable

EUR_MINI = Path(__file__).parents[1] / "fixtures" / "networks" / "eur_mini.nc"

SCIGRID_SEED = Path(__file__).parents[2] / "scripts" / "seed-networks" / "scigrid-de.nc"


def _record(n: pypsa.Network, tmp_path: Path) -> Path:
    path = tmp_path / "record"
    write_record_dir(n, path)
    return path


def _wide(frame: pd.DataFrame, n: pypsa.Network) -> pd.DataFrame:
    """A long view as `snapshot x name`, in the network's own snapshot order."""
    wide = frame.pivot_table(
        index="snapshot", columns="name", values="value", aggfunc="first"
    )
    return wide.reindex(n.snapshots)


def _sited() -> pypsa.Network:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=3, freq="h"))
    n.add("Carrier", ["AC", "H2", "wind", "gas"])
    n.add("Bus", ["a", "b"], carrier="AC")
    n.add("Bus", "h", carrier="H2")
    n.add("Generator", "wind1", bus="a", carrier="wind", p_nom=10.0, efficiency=0.4)
    n.add("Generator", "plain", bus="a", p_nom=3.0)
    n.add(
        "Link",
        "l3",
        bus0="a",
        bus1="b",
        bus2="h",
        p_nom=5.0,
        efficiency=0.9,
        efficiency2=0.3,
    )
    return n


def test_the_static_view_carries_the_carrier_and_refilled_defaults(
    tmp_path: Path,
) -> None:
    with open_record(_record(_sited(), tmp_path)) as reader:
        frame = reader.query(f"SELECT * FROM {reader.static_view('Generator')}")
        columns = reader.static_columns("Generator")

    by_name = frame.set_index("name")
    assert by_name.loc["wind1", "carrier"] == "wind"
    # No carrier row falls back to the registry default.
    assert by_name.loc["plain", "carrier"] == ""
    # The writer drops default cells; the view refills them, typed.
    assert by_name.loc["plain", "capital_cost"] == 0.0
    assert not bool(by_name.loc["plain", "p_nom_extendable"])
    assert bool(by_name.loc["plain", "active"])
    assert np.isinf(by_name.loc["plain", "p_nom_max"])
    assert columns["p_nom"] == "DOUBLE"
    assert columns["p_nom_extendable"] == "BOOLEAN"
    assert columns["carrier"] == "VARCHAR"


def test_a_carrier_less_type_has_no_carrier_column(tmp_path: Path) -> None:
    with open_record(_record(_sited(), tmp_path)) as reader:
        assert "carrier" not in reader.static_columns("Carrier")
        assert "carrier" in reader.static_columns("Bus")


def test_the_connection_view_gives_roles_in_port_order(tmp_path: Path) -> None:
    with open_record(_record(_sited(), tmp_path)) as reader:
        link = reader.query(
            f"SELECT * FROM {reader.connections_view('Link')} ORDER BY order_key"
        )
        generator = reader.query(
            f"SELECT * FROM {reader.connections_view('Generator')} WHERE name = 'plain'"
        )

    assert list(zip(link["bus"], link["role"], link["order_key"], strict=True)) == [
        ("a", "input", 0),
        ("b", "output", 1),
        ("h", "output", 2),
    ]
    assert list(generator["role"]) == ["attached"]
    assert list(generator["order_key"]) == [0]


def test_the_output_views_match_the_solved_network(tmp_path: Path) -> None:
    n = solved(dispatch_network())
    with open_record(_record(n, tmp_path)) as reader:
        p0 = reader.query(f"SELECT * FROM {reader.output_view('p0')}")
        p = reader.query(f"SELECT * FROM {reader.output_view('p')}")

    assert list(p0.columns) == list(LONG_COLUMNS)
    wide = _wide(p0, n)
    np.testing.assert_allclose(
        wide[list(n.links_t.p0.columns)].to_numpy(),
        n.links_t.p0.to_numpy(),
        atol=1e-6,
    )
    by_name = p.pivot_table(
        index="snapshot", columns="name", values="value", aggfunc="first"
    ).reindex(n.snapshots)
    # `p` holds the one-port types' flows; a bus balance is no record attribute.
    for name in n.generators_t.p.columns:
        np.testing.assert_allclose(by_name[name], n.generators_t.p[name], atol=1e-6)
    assert not set(n.buses_t.p.columns) & set(by_name.columns) - set(
        n.loads_t.p.columns
    )


def test_input_efficiency_holds_link_port_one_and_generator_rows(
    tmp_path: Path,
) -> None:
    with open_record(_record(_sited(), tmp_path)) as reader:
        rows = reader.query(f"SELECT * FROM {reader.attribute_view('efficiency')}")
        second = reader.query(f"SELECT * FROM {reader.attribute_view('efficiency2')}")
        specs = reader.attribute_specs("Link")

    by_name = rows.set_index("name")
    assert by_name.loc["l3", "bus"] == "b"
    assert by_name.loc["l3", "value"] == pytest.approx(0.9)
    assert by_name.loc["wind1", "bus"] == "a"
    assert by_name.loc["wind1", "value"] == pytest.approx(0.4)
    assert set(second["name"]) == {"l3"}
    assert second["bus"].iloc[0] == "h"
    assert second["value"].iloc[0] == pytest.approx(0.3)
    assert specs["efficiency2"]["connection"] is True
    assert specs["efficiency2"]["time_varying"] is True
    assert specs["efficiency2"]["dtype"] == "DOUBLE"


def test_attribute_specs_advertise_only_what_a_view_serves(tmp_path: Path) -> None:
    with open_record(_record(_sited(), tmp_path)) as reader:
        specs = reader.attribute_specs("Link")
        columns = reader.static_columns("Link")

    # Topology is the connection view's, never a static attribute.
    assert not {"bus0", "bus1", "bus2"} & set(specs)
    # Every static spec is a column of the static view.
    for name, spec in specs.items():
        assert spec["time_varying"] or name in columns, name


def test_absent_facts_are_empty_typed_views(tmp_path: Path) -> None:
    with open_record(_record(_sited(), tmp_path)) as reader:
        empty = reader.query(f"SELECT * FROM {reader.output_view('p_nom_opt')}")
        unknown = reader.query(f"SELECT * FROM {reader.attribute_view('nonesuch')}")

    for frame in (empty, unknown):
        assert frame.empty
        assert list(frame.columns) == list(LONG_COLUMNS)


def test_eur_mini_imports_with_the_names_pypsa_gives_on_load(tmp_path: Path) -> None:
    n = pypsa.Network(str(EUR_MINI))
    path = _record(n, tmp_path)

    with open_record(path) as reader:
        for c in n.components:
            if c.static.empty or c.name not in reader.components:
                continue
            names = reader.query(f"SELECT name FROM {reader.static_view(c.name)}")
            assert sorted(names["name"]) == sorted(c.static.index), c.name

    assert list(load_network(path).buses.index) == list(n.buses.index)


def test_the_committed_scigrid_seed_round_trips(tmp_path: Path) -> None:
    n = pypsa.Network(SCIGRID_SEED)
    path = _record(n, tmp_path)

    back = load_network(path)
    assert set(back.buses.index) == set(n.buses.index)
    assert set(back.lines.index) == set(n.lines.index)
    assert len(back.snapshots) == len(n.snapshots)
    assert back.objective == pytest.approx(n.objective)
    assert back.generators_t.p.shape == n.generators_t.p.shape


def test_a_timestamp_axis_is_flagged(tmp_path: Path) -> None:
    with open_record(_record(_sited(), tmp_path)) as reader:
        assert reader.snapshot_is_timestamp is True
        assert reader.snapshot_count == 3


_STALE = "the record was written by an older record format and cannot be read"


def _edit_manifest(path: Path, edit: Callable[[dict[str, Any]], None]) -> None:
    manifest = path / "manifest.json"
    body = json.loads(manifest.read_text())
    edit(body)
    manifest.write_text(json.dumps(body))


def test_an_old_layout_manifest_is_stale(tmp_path: Path) -> None:
    path = _record(_sited(), tmp_path)

    def old_layout(body: dict[str, Any]) -> None:
        body["schema"].pop("meta")
        body["meta"]["pypsa"] = {"attributes": {"name": "old"}}

    _edit_manifest(path, old_layout)

    with pytest.raises(StaleRecordError) as excinfo:
        open_datarecord(path)

    assert excinfo.value.detail == _STALE
    with pytest.raises(StaleRecordError), open_record(path):
        pass


def test_a_manifest_without_schema_meta_attributes_is_stale(tmp_path: Path) -> None:
    path = _record(_sited(), tmp_path)
    _edit_manifest(path, lambda body: body["schema"]["meta"].pop("attributes"))

    with pytest.raises(StaleRecordError) as excinfo:
        open_datarecord(path)

    assert excinfo.value.detail == _STALE


def test_a_garbled_manifest_is_corrupt(tmp_path: Path) -> None:
    path = _record(_sited(), tmp_path)
    (path / "manifest.json").write_text('{"schema": ')

    with pytest.raises(CorruptRecordError, match="manifest"):
        open_datarecord(path)


def test_the_record_outlives_its_workspace_handle(tmp_path: Path) -> None:
    record = open_datarecord(_record(_sited(), tmp_path))
    gc.collect()

    assert record.dimensions["snapshot"].count("*").fetchall() == [(3,)]
    record.workspace.close()


def _components() -> pypsa.Network:
    n = pypsa.Network()
    n.add("Bus", ["a", "b", "c"])
    n.add("Generator", "g", bus="a")
    n.add("Line", "ln", bus0="a", bus1="b")
    n.add("Link", "lk", bus0="a", bus1="b", bus2="c")
    return n


def test_port_columns_of_a_one_port_type() -> None:
    c = _components().components["Generator"]

    assert port_columns(c) == {
        "bus": ("bus", 0),
        "p": ("p", 0),
        "q": ("q", 0),
        "efficiency": ("efficiency", 0),
    }


def test_port_columns_of_a_branch() -> None:
    c = _components().components["Line"]

    assert port_columns(c) == {
        "bus0": ("bus", 0),
        "bus1": ("bus", 1),
        "p0": ("p", 0),
        "p1": ("p", 1),
        "q0": ("q", 0),
        "q1": ("q", 1),
    }


def test_port_columns_of_a_three_port_link() -> None:
    columns = port_columns(_components().components["Link"])

    assert columns["bus0"] == ("bus", 0)
    assert columns["bus2"] == ("bus", 2)
    assert columns["p0"] == ("p", 0)
    assert columns["p2"] == ("p", 2)
    assert columns["efficiency"] == ("efficiency", 1)
    assert columns["efficiency2"] == ("efficiency", 2)
    assert "efficiency0" not in columns


def test_the_name_helpers_invert_each_other() -> None:
    assert record_name("Link", "efficiency2") == ("efficiency", 2)
    assert record_name("Link", "efficiency") == ("efficiency", 1)
    assert record_name("Link", "p_nom") == ("p_nom", None)
    assert record_name("Generator", "p") == ("p", 0)
    assert record_name("Line", "bus1") == ("bus", 1)
    assert pypsa_name("Link", "efficiency", 1) == "efficiency"
    assert pypsa_name("Link", "efficiency", 2) == "efficiency2"
    assert pypsa_name("Link", "p", 2) == "p2"
    assert pypsa_name("Generator", "p", 0) == "p"
    assert pypsa_name("Generator", "p_nom") == "p_nom"


def test_a_record_round_trips_through_load_network(tmp_path: Path) -> None:
    n = solved(dispatch_network())
    built = load_network(_record(n, tmp_path))

    assert list(built.buses.index) == list(n.buses.index)
    assert built.objective == pytest.approx(n.objective)
    pd.testing.assert_frame_equal(
        built.generators_t.p, n.generators_t.p, check_freq=False, atol=1e-6
    )


def _three_port_link() -> pypsa.Network:
    n = pypsa.Network()
    n.set_snapshots(pd.date_range("2024-01-01", periods=3, freq="h"))
    n.add("Carrier", ["AC", "H2", "gas"])
    n.add("Bus", ["a", "b"], carrier="AC")
    n.add("Bus", "h", carrier="H2")
    n.add("Generator", "g", bus="a", p_nom=20.0, marginal_cost=1.0)
    n.add("Load", "d", bus="b", p_set=[1.0, 2.0, 3.0])
    n.add("Load", "dh", bus="h", p_set=[1.0 / 3, 2.0 / 3, 1.0])
    n.add(
        "Link",
        "l3",
        bus0="a",
        bus1="b",
        bus2="h",
        p_nom=20.0,
        efficiency=0.9,
        efficiency2=0.3,
    )
    return solved(n)


def test_a_link_output_p_is_its_internal_flow_not_its_port_rows(
    tmp_path: Path,
) -> None:
    n = _three_port_link()
    with open_record(_record(n, tmp_path)) as reader:
        rows = reader.query(f"SELECT * FROM {reader.output_view('p')}")

    link = rows[rows["name"] == "l3"]
    assert len(link) == len(n.snapshots)
    expected = n.c["Link"].dynamic["p"]["l3"]
    np.testing.assert_allclose(
        _wide(link, n)["l3"].to_numpy(), expected.to_numpy(), atol=1e-6
    )
    assert "bus" not in link.columns or link["bus"].isna().all()


def test_the_internal_flow_name_maps_both_ways() -> None:
    assert record_name("Link", "p") == ("p_internal", None)
    assert pypsa_name("Link", "p_internal") == "p"


@pytest.mark.parametrize("component", ["Bus", "Generator"])
def test_static_columns_do_not_depend_on_the_hash_seed(
    tmp_path: Path, component: str
) -> None:
    path = _record(_sited(), tmp_path)
    code = (
        "import sys;from pathlib import Path;"
        "from recordstats.cache import open_record;"
        "r=open_record(Path(sys.argv[1]));"
        "print(list(r.static_columns(sys.argv[2])))"
    )
    outputs = {
        subprocess.run(
            [sys.executable, "-c", code, str(path), component],
            env={**os.environ, "PYTHONHASHSEED": seed},
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        for seed in ("1", "2", "3")
    }
    assert len(outputs) == 1


def test_descriptions_pass_through_the_reader(tmp_path: Path) -> None:
    registry = pypsa.components.types.get("Generator")
    with open_record(_record(_sited(), tmp_path)) as reader:
        spec = reader.attribute_specs("Generator")["p_nom"]
        component = reader.component_description("Generator")
        missing = reader.component_description("NoSuchType")
        bus = reader.resolve_attribute("Bus", "v_nom")

    assert spec["description"] == registry.defaults.loc["p_nom", "description"]
    assert component
    assert component == registry.description
    assert missing is None
    assert bus.description
