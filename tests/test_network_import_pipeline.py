"""The network import pipeline, unit level.

Covers the size-limited streaming write, the name collision fix that must never
drop a network, and metadata extraction off a tiny in-memory PyPSA network.
"""

from pathlib import Path

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.services.network import (
    NetworkCollectionService,
    NetworkService,
    make_temp_path,
    stream_to_file_with_limit,
)
from pypsa_app.backend.settings import settings


# --- stream_to_file_with_limit -------------------------------------------


def test_stream_writes_all_chunks(tmp_path: Path) -> None:
    dest = tmp_path / "out.bin"

    written = stream_to_file_with_limit([b"ab", b"", b"cde"], dest, max_bytes=100)

    assert written == 5
    assert dest.read_bytes() == b"abcde"


def test_stream_raises_when_the_limit_is_exceeded(tmp_path: Path) -> None:
    dest = tmp_path / "toobig.bin"

    with pytest.raises(ValueError, match="too large"):
        stream_to_file_with_limit([b"x" * 6, b"y" * 6], dest, max_bytes=10)


# --- _generate_unique_names_from_paths -----------------------------------


def test_colliding_stems_are_disambiguated_by_parent() -> None:
    paths = [Path("/a/net.nc"), Path("/b/net.nc")]

    names = NetworkCollectionService._generate_unique_names_from_paths(paths)

    assert names == ["net", "b_net"]


def test_no_network_is_dropped_when_parents_collide_too() -> None:
    """Three identical paths still yield three distinct names."""
    paths = [Path("/x/net.nc"), Path("/x/net.nc"), Path("/x/net.nc")]

    names = NetworkCollectionService._generate_unique_names_from_paths(paths)

    assert names == ["net", "x_net", "x_net_2"]
    assert len(set(names)) == len(paths)


# --- make_temp_path -------------------------------------------------------


def test_make_temp_path_is_user_scoped_and_unique(app_factory) -> None:
    app_factory()

    first = make_temp_path("user-1")
    second = make_temp_path("user-1")

    assert first.parent.name == "user-1"
    assert first.parent.is_dir()
    assert first != second


# --- metadata / dimensions extraction ------------------------------------


@pytest.fixture
def tiny_network_file(app_factory) -> Path:
    """A network with named snapshots and one bus, inside the allowed dir.

    NetworkService runs the path through validate_path, which only admits files
    under settings.networks_path, so app_factory points data_dir at tmp_path.
    """
    app_factory()
    n = pypsa.Network()
    n.name = "tiny"
    n.set_snapshots(pd.date_range("2020-01-01", periods=4, freq="h"))
    n.add("Bus", "b0", carrier="AC")
    out = settings.networks_path / "tiny.nc"
    out.parent.mkdir(parents=True, exist_ok=True)
    n.export_to_netcdf(out)
    return out


def test_extract_database_info_reports_name_and_components(
    tiny_network_file: Path,
) -> None:
    service = NetworkService(tiny_network_file, use_cache=False)

    info = service.extract_database_info()

    assert info["name"] == "tiny"
    assert info["components_count"]["Bus"] == 1


def test_extract_dimensions_counts_snapshots(tiny_network_file: Path) -> None:
    service = NetworkService(tiny_network_file, use_cache=False)

    dims = service.extract_database_info()["dimensions"]

    assert dims["timesteps"]["count"] == 4
    assert "start" in dims["timesteps"]
    assert dims["timesteps"]["freq"] == "h"
    assert dims["periods"]["count"] == 0


def test_file_size_reads_from_disk(tiny_network_file: Path) -> None:
    service = NetworkService(tiny_network_file, use_cache=False)

    assert service.get_file_size() == tiny_network_file.stat().st_size
