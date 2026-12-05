"""The `stat_ports` layer on a small hand-built network."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pandas as pd
import pytest

from recordstats.assets import (
    prepare,
    transmission_branches,
)
from recordstats.cache import open_record
from recordstats.errors import StatisticsQueryError
from recordstats.query import StatisticsQuery
from tests.recordstats.networks import (
    dispatch_network,
    timed_network,
    write_record_dir,
)

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from recordstats.reader import RecordReader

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
def reader(tmp_path_factory: pytest.TempPathFactory) -> Iterator[RecordReader]:
    path: Path = tmp_path_factory.mktemp("assets") / "record"
    write_record_dir(dispatch_network(), path)
    with open_record(path) as handle:
        yield handle


def ports(reader: RecordReader, **filters: object) -> pd.DataFrame:
    query = StatisticsQuery(metric="supply", networks=["n"], filters=filters)
    ctx = prepare(reader, query, COMPONENTS, ("carrier",))
    return reader.query(
        f"SELECT * FROM {ctx.ports} ORDER BY component, name, port_index"
    )


def test_default_is_port_zero_of_active_assets(reader: RecordReader) -> None:
    frame = ports(reader)
    assert set(frame["port_index"]) == {0}
    assert "solarX" not in set(frame["name"])  # active=False
    assert {"wind1", "line1", "dc1", "batt1", "store1", "load1"} <= set(frame["name"])


def test_bus_carrier_widens_to_all_ports(reader: RecordReader) -> None:
    frame = ports(reader, bus_carrier="H2")
    rows = set(zip(frame["name"], frame["port_index"], frame["bus"], strict=True))
    assert rows == {
        ("electro1", 1, "h0"),
        ("conv3", 2, "h0"),
        ("pipeline1", 0, "h0"),
        ("pipeline1", 1, "h1"),
        ("store1", 0, "h0"),
        ("load_h0", 0, "h0"),
    }


def test_port_efficiency_follows_pypsa(reader: RecordReader) -> None:
    frame = ports(reader, at_port="all").set_index(["name", "port_index"])["efficiency"]
    assert frame[("wind1", 0)] == 1
    assert (frame[("line1", 0)], frame[("line1", 1)]) == (-1, 1)
    assert (frame[("tr1", 0)], frame[("tr1", 1)]) == (-1, 1)
    assert [frame[("electro1", p)] for p in (0, 1)] == [-1, 0.7]
    assert [frame[("conv3", p)] for p in (0, 1, 2)] == [-1, 0.5, 0.3]
    assert frame[("dc1", 1)] == 1  # default efficiency, no stored row


def test_energy_sign_is_minus_one_on_branches(reader: RecordReader) -> None:
    frame = ports(reader, at_port="all").groupby("name")["sign"].first()
    assert (frame["line1"], frame["conv3"]) == (-1, -1)
    assert (frame["wind1"], frame["batt1"]) == (1, 1)
    assert frame["load1"] == -1


def test_one_port_has_an_empty_port_label(reader: RecordReader) -> None:
    frame = ports(reader, at_port="all").set_index(["name", "port_index"])["port"]
    assert frame[("wind1", 0)] == ""
    assert (frame[("conv3", 0)], frame[("conv3", 2)]) == ("0", "2")


def test_carrier_filter_exact_regex_and_list(reader: RecordReader) -> None:
    # tr1 is a Transformer, which has no carrier column and is never filtered.
    assert set(ports(reader, carrier="wind")["name"]) == {"wind1", "tr1"}
    assert set(ports(reader, carrier="^h")["name"]) == {"store1", "load_h0", "tr1"}
    assert set(ports(reader, carrier=["DC", "wind"])["name"]) == {"dc1", "wind1", "tr1"}


def test_at_port_beyond_the_ports_gives_nothing(reader: RecordReader) -> None:
    assert ports(reader, at_port=[3]).empty


def test_unused_link_ports_are_rows_with_an_empty_bus(reader: RecordReader) -> None:
    # pypsa counts a link's empty port, which only a bus_carrier filter drops.
    frame = ports(reader, at_port=[2]).set_index("name")
    assert set(frame.index) == {"conv3", "dc1", "electro1", "pipeline1"}
    assert frame.loc["conv3", "bus"] != ""
    for name in ("dc1", "electro1", "pipeline1"):
        assert frame.loc[name, "bus"] == ""
        assert pd.isna(frame.loc[name, "bus_carrier"])
        assert frame.loc[name, "efficiency"] == 1  # the default, no stored row
    assert set(ports(reader, at_port=[2], bus_carrier=".*")["name"]) == {"conv3"}


def test_components_without_a_carrier_column_ignore_the_carrier_filter(
    reader: RecordReader,
) -> None:
    # pypsa leaves a type without a `carrier` column unfiltered.
    frame = ports(reader, carrier="nothing-has-this")
    without = {c for c in COMPONENTS if "carrier" not in reader.static_columns(c)}
    assert set(frame["component"]) == without


def test_transmission_branches_use_exact_carriers(reader: RecordReader) -> None:
    ac = transmission_branches(reader, "AC")
    assert list(ac.columns) == ["component", "name", "carrier", "bus_carrier"]
    assert set(zip(ac["component"], ac["name"], strict=True)) == {
        ("Line", "line1"),
        ("Link", "conv3"),
        ("Link", "dc1"),
        ("Transformer", "tr1"),
    }
    assert set(transmission_branches(reader, "H2")["name"]) == {"pipeline1"}
    assert transmission_branches(reader, "A.").empty  # exact, not a regex
    assert set(transmission_branches(reader, None)["name"]) == {
        "line1",
        "conv3",
        "dc1",
        "tr1",
        "pipeline1",
    }


@pytest.fixture(scope="module")
def odd_names(tmp_path_factory: pytest.TempPathFactory) -> Iterator[RecordReader]:
    """Carriers named like regexes that do not compile."""
    n = timed_network()
    n.add("Carrier", ["a(", "*", "plain"])
    n.add("Bus", "b0", carrier="a(")
    n.add("Bus", "b1", carrier="plain")
    n.add("Generator", "g0", bus="b0", carrier="*", p_nom=1.0)
    n.add("Generator", "g1", bus="b1", carrier="plain", p_nom=1.0)
    path: Path = tmp_path_factory.mktemp("odd") / "record"
    write_record_dir(n, path)
    with open_record(path) as handle:
        yield handle


def _generators(reader: RecordReader, **filters: object) -> set[str]:
    query = StatisticsQuery(metric="supply", networks=["n"], filters=filters)
    ctx = prepare(reader, query, ["Generator"], ("carrier",))
    return set(reader.query(f"SELECT name FROM {ctx.ports}")["name"])


def test_a_carrier_named_like_a_bad_regex_matches_exactly(
    odd_names: RecordReader,
) -> None:
    assert _generators(odd_names, bus_carrier="a(") == {"g0"}
    assert _generators(odd_names, carrier="*") == {"g0"}


@pytest.mark.parametrize("field", ["carrier", "bus_carrier"])
def test_a_bad_regex_that_names_no_carrier_is_refused(
    odd_names: RecordReader, field: str
) -> None:
    with pytest.raises(StatisticsQueryError, match=field):
        _generators(odd_names, **{field: "b("})
