"""The record layout, read back through `open_record`.

Each test writes a network to a record and reads it through the stable SQL views,
the contract every consumer relies on.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pypsa
import pytest

from recordstats.cache import open_record
from recordstats.errors import StaleRecordError
from recordstats.record import LONG_COLUMNS, load_network, open_datarecord
from tests.recordstats.networks import (
    dispatch_network,
    example_network,
    solved,
    write_record_dir,
)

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
    # `p` holds the one-port types' flows and the buses' own balance.
    for name in n.generators_t.p.columns:
        np.testing.assert_allclose(by_name[name], n.generators_t.p[name], atol=1e-6)
    for name in n.buses_t.p.columns:
        np.testing.assert_allclose(by_name[name], n.buses_t.p[name], atol=1e-6)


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


def test_scigrid_de_imports_with_the_names_pypsa_gives_on_load(tmp_path: Path) -> None:
    n = example_network("scigrid_de")
    # One attribute has one dtype across types, and the example's Bus voltage
    # and frequency are text where Line's are floats.
    for column in ("voltage", "frequency"):
        n.buses[column] = pd.to_numeric(n.buses[column], errors="coerce")
    path = _record(n, tmp_path)

    with open_record(path) as reader:
        for ctype in ("Bus", "Line", "Load", "Transformer"):
            names = reader.query(f"SELECT name FROM {reader.static_view(ctype)}")
            assert sorted(names["name"]) == sorted(n.components[ctype].static.index)
        # The fork's names for clashing members: `<name>-<Type>`.
        assert "1-Line" in set(
            reader.query(f"SELECT name FROM {reader.static_view('Line')}")["name"]
        )


def test_the_committed_scigrid_seed_round_trips(tmp_path: Path) -> None:
    n = pypsa.Network(SCIGRID_SEED)
    path = _record(n, tmp_path)

    back = load_network(path)
    assert set(back.buses.index) == set(n.buses.index)
    assert set(back.lines.index) == set(n.lines.index)
    assert len(back.snapshots) == len(n.snapshots)
    assert back.objective == pytest.approx(n.objective)
    assert back.generators_t.p.shape == n.generators_t.p.shape


def test_an_integer_snapshot_axis_is_positional(tmp_path: Path) -> None:
    n = solved(dispatch_network(snapshots=pd.RangeIndex(6)))
    with open_record(_record(n, tmp_path)) as reader:
        axis = reader.query(f"SELECT * FROM {reader.snapshot_axis}")
        count = reader.snapshot_count
        is_timestamp = reader.snapshot_is_timestamp
        p = reader.query(f"SELECT snapshot FROM {reader.output_view('p')}")

    assert is_timestamp is False
    assert count == 6
    assert list(axis.columns) == ["snapshot"]
    assert list(axis["snapshot"]) == list(range(6))
    assert set(p["snapshot"]) == set(range(6))


def test_a_timestamp_axis_is_flagged(tmp_path: Path) -> None:
    with open_record(_record(_sited(), tmp_path)) as reader:
        assert reader.snapshot_is_timestamp is True
        assert reader.snapshot_count == 3


def test_a_manifest_without_pypsa_meta_is_stale(tmp_path: Path) -> None:
    path = _record(_sited(), tmp_path)
    manifest = path / "manifest.json"
    body = json.loads(manifest.read_text())
    body["meta"].pop("pypsa")
    manifest.write_text(json.dumps(body))

    with pytest.raises(StaleRecordError) as excinfo:
        open_datarecord(path)

    assert excinfo.value.detail == (
        "the record was written by an older record format and cannot be read"
    )
    with pytest.raises(StaleRecordError), open_record(path):
        pass


def test_a_record_round_trips_through_load_network(tmp_path: Path) -> None:
    n = solved(dispatch_network())
    built = load_network(_record(n, tmp_path))

    assert list(built.buses.index) == list(n.buses.index)
    assert built.objective == pytest.approx(n.objective)
    pd.testing.assert_frame_equal(
        built.generators_t.p, n.generators_t.p, check_freq=False, atol=1e-6
    )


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
