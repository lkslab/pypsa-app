"""The `stat_ports` layer on a small hand-built network."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.kernel.record_views import record_sql
from pypsa_app.backend.services.statistics.assets import (
    prepare,
    transmission_branches,
)
from pypsa_app.backend.services.statistics.query import (
    StatisticsQuery,
    StatisticsQueryError,
)
from tests.helpers.networks import dispatch_network

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from pypsa_app.backend.kernel.record_views import RecordSQL

COMPONENTS = [
    "Generator",
    "Line",
    "Link",
    "Load",
    "StorageUnit",
    "Store",
    "Transformer",
]


@pytest.fixture(scope="module")
def sql(tmp_path_factory: pytest.TempPathFactory) -> Iterator[RecordSQL]:
    path: Path = tmp_path_factory.mktemp("assets") / "record"
    write_network_record(dispatch_network(), path)
    with record_sql(path) as handle:
        yield handle


def ports(sql: RecordSQL, **filters: object) -> pd.DataFrame:
    query = StatisticsQuery(metric="supply", networks=["n"], filters=filters)
    ctx = prepare(sql, query, COMPONENTS, ("carrier",))
    return sql.query(f"SELECT * FROM {ctx.ports} ORDER BY component, name, port_index")


def test_default_is_port_zero_of_active_assets(sql: RecordSQL) -> None:
    frame = ports(sql)
    assert set(frame["port_index"]) == {0}
    assert "solarX" not in set(frame["name"])  # active=False
    assert {"wind1", "line1", "dc1", "batt1", "store1", "load1"} <= set(frame["name"])


def test_bus_carrier_widens_to_all_ports(sql: RecordSQL) -> None:
    frame = ports(sql, bus_carrier="H2")
    rows = set(zip(frame["name"], frame["port_index"], frame["bus"], strict=True))
    assert rows == {
        ("electro1", 1, "h0"),
        ("conv3", 2, "h0"),
        ("pipeline1", 0, "h0"),
        ("pipeline1", 1, "h1"),
        ("store1", 0, "h0"),
        ("load_h0", 0, "h0"),
    }


def test_port_efficiency_follows_pypsa(sql: RecordSQL) -> None:
    frame = ports(sql, at_port="all").set_index(["name", "port_index"])["efficiency"]
    assert frame[("wind1", 0)] == 1
    assert (frame[("line1", 0)], frame[("line1", 1)]) == (-1, 1)
    assert (frame[("tr1", 0)], frame[("tr1", 1)]) == (-1, 1)
    assert [frame[("electro1", p)] for p in (0, 1)] == [-1, 0.7]
    assert [frame[("conv3", p)] for p in (0, 1, 2)] == [-1, 0.5, 0.3]
    assert frame[("dc1", 1)] == 1  # default efficiency, no stored row


def test_energy_sign_is_minus_one_on_branches(sql: RecordSQL) -> None:
    frame = ports(sql, at_port="all").groupby("name")["sign"].first()
    assert (frame["line1"], frame["conv3"]) == (-1, -1)
    assert (frame["wind1"], frame["batt1"]) == (1, 1)
    assert frame["load1"] == -1


def test_one_port_has_an_empty_port_label(sql: RecordSQL) -> None:
    frame = ports(sql, at_port="all").set_index(["name", "port_index"])["port"]
    assert frame[("wind1", 0)] == ""
    assert (frame[("conv3", 0)], frame[("conv3", 2)]) == ("0", "2")


def test_carrier_filter_exact_regex_and_list(sql: RecordSQL) -> None:
    # tr1 is a Transformer, which has no carrier column and is never filtered.
    assert set(ports(sql, carrier="wind")["name"]) == {"wind1", "tr1"}
    assert set(ports(sql, carrier="^h")["name"]) == {"store1", "load_h0", "tr1"}
    assert set(ports(sql, carrier=["DC", "wind"])["name"]) == {"dc1", "wind1", "tr1"}


def test_at_port_beyond_the_ports_gives_nothing(sql: RecordSQL) -> None:
    assert ports(sql, at_port=[3]).empty


def test_unused_link_ports_are_rows_with_an_empty_bus(sql: RecordSQL) -> None:
    # pypsa counts a link's empty port, which only a bus_carrier filter drops.
    frame = ports(sql, at_port=[2]).set_index("name")
    assert set(frame.index) == {"conv3", "dc1", "electro1", "pipeline1"}
    assert frame.loc["conv3", "bus"] != ""
    for name in ("dc1", "electro1", "pipeline1"):
        assert frame.loc[name, "bus"] == ""
        assert pd.isna(frame.loc[name, "bus_carrier"])
        assert frame.loc[name, "efficiency"] == 1  # the default, no stored row
    assert set(ports(sql, at_port=[2], bus_carrier=".*")["name"]) == {"conv3"}


def test_components_without_a_carrier_column_ignore_the_carrier_filter(
    sql: RecordSQL,
) -> None:
    # pypsa leaves a type without a `carrier` column unfiltered.
    frame = ports(sql, carrier="nothing-has-this")
    without = {c for c in COMPONENTS if "carrier" not in sql.static_columns(c)}
    assert set(frame["component"]) == without


def test_transmission_branches_use_exact_carriers(sql: RecordSQL) -> None:
    ac = transmission_branches(sql, "AC")
    assert list(ac.columns) == ["component", "name", "carrier", "bus_carrier"]
    assert set(zip(ac["component"], ac["name"], strict=True)) == {
        ("Line", "line1"),
        ("Link", "conv3"),
        ("Link", "dc1"),
        ("Transformer", "tr1"),
    }
    assert set(transmission_branches(sql, "H2")["name"]) == {"pipeline1"}
    assert transmission_branches(sql, "A.").empty  # exact, not a regex
    assert set(transmission_branches(sql, None)["name"]) == {
        "line1",
        "conv3",
        "dc1",
        "tr1",
        "pipeline1",
    }


@pytest.fixture(scope="module")
def odd_names(tmp_path_factory: pytest.TempPathFactory) -> Iterator[RecordSQL]:
    """Carriers named like regexes that do not compile."""
    n = pypsa.Network()
    n.add("Carrier", ["a(", "*", "plain"])
    n.add("Bus", "b0", carrier="a(")
    n.add("Bus", "b1", carrier="plain")
    n.add("Generator", "g0", bus="b0", carrier="*", p_nom=1.0)
    n.add("Generator", "g1", bus="b1", carrier="plain", p_nom=1.0)
    path: Path = tmp_path_factory.mktemp("odd") / "record"
    write_network_record(n, path)
    with record_sql(path) as handle:
        yield handle


def _generators(sql: RecordSQL, **filters: object) -> set[str]:
    query = StatisticsQuery(metric="supply", networks=["n"], filters=filters)
    ctx = prepare(sql, query, ["Generator"], ("carrier",))
    return set(sql.query(f"SELECT name FROM {ctx.ports}")["name"])


def test_a_carrier_named_like_a_bad_regex_matches_exactly(
    odd_names: RecordSQL,
) -> None:
    assert _generators(odd_names, bus_carrier="a(") == {"g0"}
    assert _generators(odd_names, carrier="*") == {"g0"}


@pytest.mark.parametrize("field", ["carrier", "bus_carrier"])
def test_a_bad_regex_that_names_no_carrier_is_refused(
    odd_names: RecordSQL, field: str
) -> None:
    with pytest.raises(StatisticsQueryError, match=field):
        _generators(odd_names, **{field: "b("})
