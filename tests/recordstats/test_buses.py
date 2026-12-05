"""`RecordReader.bus_locations`, the one bus placement read."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, cast

import pandas as pd
import pytest

from recordstats.buses import LAT_RANGE, LON_RANGE, bus_locations
from recordstats.cache import open_record
from tests.recordstats.fixtures import group_of
from tests.recordstats.networks import timed_network, write_record_dir

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    import pypsa

    from recordstats.reader import RecordReader
    from tests.recordstats.fixtures import FixtureStore

pytestmark = group_of("ac_dc_meshed")


COLUMNS = ["name", "carrier", "location", "x", "y"]


@pytest.fixture
def locations_of(tmp_path: Path) -> Iterator[Any]:
    """A factory reading `bus_locations` off a network's record."""
    opened: list[RecordReader] = []

    def read(n: pypsa.Network) -> pd.DataFrame:
        path = tmp_path / f"record-{len(opened)}"
        write_record_dir(n, path)
        reader = open_record(path)
        opened.append(reader)
        return reader.bus_locations()

    yield read
    for reader in opened:
        reader.close()


def _network(*buses: dict[str, Any]) -> pypsa.Network:
    n = timed_network()
    n.add("Carrier", ["AC", "H2"])
    for bus in buses:
        n.add("Bus", **bus)
    return n


def _row(frame: pd.DataFrame, name: str) -> pd.Series:
    return frame.set_index("name").loc[name]


def test_ranges_are_explore_ranges() -> None:
    assert LON_RANGE == (-180.0, 180.0)
    assert LAT_RANGE == (-90.0, 90.0)


def test_meshed_example_places_every_bus(stats_fixtures: FixtureStore) -> None:
    member = stats_fixtures.get("ac_dc_meshed").members[0]
    frame = stats_fixtures.reader(member).bus_locations()

    assert list(frame.columns) == COLUMNS
    assert frame["x"].notna().all()
    assert frame["y"].notna().all()
    assert (frame["location"] == frame["name"]).all()
    expected = member.network.buses.carrier.sort_index()
    assert frame["carrier"].tolist() == expected.tolist()


def test_attached_bus_takes_its_location_coordinates(locations_of: Any) -> None:
    frame = locations_of(
        _network(
            {"name": "A", "carrier": "AC", "x": 10.0, "y": 50.0},
            {"name": "H", "carrier": "H2", "x": 1.0, "y": 2.0, "location": "A"},
        )
    )

    h2 = _row(frame, "H")
    assert h2["location"] == "A"
    assert (h2["x"], h2["y"]) == (10.0, 50.0)


def test_out_of_range_bus_is_present_but_unplaced(locations_of: Any) -> None:
    frame = locations_of(
        _network(
            {"name": "A", "x": 10.0, "y": 50.0},
            {"name": "Bad", "x": 500.0, "y": 50.0},
        )
    )

    assert list(frame["name"]) == ["A", "Bad"]
    assert math.isnan(_row(frame, "Bad")["x"])
    assert math.isnan(_row(frame, "Bad")["y"])


def test_location_naming_an_invalid_bus_keeps_own_coordinates(
    locations_of: Any,
) -> None:
    frame = locations_of(
        _network(
            {"name": "Bad", "x": 500.0, "y": 50.0},
            {"name": "H", "carrier": "H2", "x": 3.0, "y": 4.0, "location": "Bad"},
        )
    )

    h2 = _row(frame, "H")
    assert h2["location"] == "Bad"
    assert (h2["x"], h2["y"]) == (3.0, 4.0)


def test_empty_location_maps_a_bus_to_itself(locations_of: Any) -> None:
    frame = locations_of(
        _network(
            {"name": "A", "x": 1.0, "y": 2.0, "location": ""},
            {"name": "B", "x": 3.0, "y": 4.0, "location": "A"},
        )
    )

    assert _row(frame, "A")["location"] == "A"


def test_origin_is_placed(locations_of: Any) -> None:
    frame = locations_of(_network({"name": "Z", "x": 0.0, "y": 0.0}))

    assert (_row(frame, "Z")["x"], _row(frame, "Z")["y"]) == (0.0, 0.0)


def test_record_without_buses_is_the_empty_frame(locations_of: Any) -> None:
    frame = locations_of(timed_network())

    assert list(frame.columns) == COLUMNS
    assert frame.empty


def test_frame_is_ordered_by_name(locations_of: Any) -> None:
    frame = locations_of(
        _network(
            {"name": "c", "x": 1.0, "y": 1.0},
            {"name": "a", "x": 2.0, "y": 2.0},
            {"name": "b", "x": 3.0, "y": 3.0},
        )
    )

    assert list(frame["name"]) == ["a", "b", "c"]


def test_missing_carrier_column_reads_none() -> None:
    class Stub:
        components = ("Bus",)

        def static(self, component: str) -> pd.DataFrame:
            return pd.DataFrame({"name": ["A"], "x": [1.0], "y": [2.0]})

    frame = bus_locations(cast("RecordReader", Stub()))

    assert frame["carrier"].tolist() == [None]
    assert frame["x"].tolist() == [1.0]


def test_missing_coordinate_column_places_nothing() -> None:
    class Stub:
        components = ("Bus",)

        def static(self, component: str) -> pd.DataFrame:
            return pd.DataFrame({"name": ["A"], "carrier": ["AC"], "x": [1.0]})

    frame = bus_locations(cast("RecordReader", Stub()))

    assert frame["x"].isna().all()
    assert frame["y"].isna().all()
