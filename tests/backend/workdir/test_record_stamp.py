"""The conversion stamp's name and currency, written at conversion and read back."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pandas as pd
import pypsa
import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.networks.scan import display_name
from pypsa_app.backend.workdir.record import (
    RECORD_FORMAT,
    ConversionStamp,
    convert_to_record,
    is_record_dir,
    read_stamp,
    write_network_record,
)

if TYPE_CHECKING:
    from pathlib import Path


def _network(name: str) -> pypsa.Network:
    # Records need timestamp snapshots.
    n = pypsa.Network(name=name)
    n.set_snapshots(pd.date_range("2024-01-01", periods=2, freq="h"))
    n.add("Bus", "b")
    return n


def _convert(tmp_path: Path, currency: str | None) -> Path:
    n = _network("net")
    source = tmp_path / "net.nc"
    n.export_to_netcdf(source)
    dest = tmp_path / "net.record"
    convert_to_record(
        source,
        dest,
        staging_root=tmp_path / "staging",
        origin="converted",
        source_path=None,
        run_id=None,
        display_name="net.nc",
        replace=True,
        currency=currency,
    )
    return dest


def test_a_stamp_round_trips_its_currency(tmp_path: Path) -> None:
    stamp = read_stamp(_convert(tmp_path, "EUR"))
    assert stamp is not None
    assert stamp.currency == "EUR"


def test_a_stamp_without_a_currency_reads_none(tmp_path: Path) -> None:
    stamp = read_stamp(_convert(tmp_path, None))
    assert stamp is not None
    assert stamp.currency is None


def test_a_manifest_stamped_before_currency_existed_reads_none(tmp_path: Path) -> None:
    record = _convert(tmp_path, "EUR")
    manifest = record / "manifest.json"
    data = json.loads(manifest.read_text())
    del data["meta"]["pypsa_app"]["currency"]
    manifest.write_text(json.dumps(data))
    stamp = read_stamp(record)
    assert stamp is not None
    assert stamp.currency is None


def test_an_unnamed_network_is_stamped_with_its_file_stem(tmp_path: Path) -> None:
    n = _network("")
    source = tmp_path / "solved_2030.nc"
    n.export_to_netcdf(source)
    dest = tmp_path / "solved_2030.record"
    convert_to_record(
        source,
        dest,
        staging_root=tmp_path / "staging",
        origin="converted",
        source_path=None,
        run_id=None,
        display_name="solved_2030.nc",
        replace=True,
        currency=None,
    )
    stamp = read_stamp(dest)
    assert stamp is not None
    assert stamp.name == "solved_2030"


def test_a_record_stamped_with_the_pypsa_default_name_lists_its_stem() -> None:
    stamp = ConversionStamp(
        format=RECORD_FORMAT, name="Unnamed Network", origin="converted"
    )
    assert display_name(stamp, "results/networks/solved_2030.record") == "solved_2030"


def test_the_stamp_lands_in_the_manifest_meta_beside_the_a3_schema(
    tmp_path: Path,
) -> None:
    record = _convert(tmp_path, "EUR")
    manifest = json.loads((record / "manifest.json").read_text())
    assert manifest["meta"]["pypsa_app"] == read_stamp(record).model_dump()
    assert manifest["meta"]["pypsa_app"]["format"] == RECORD_FORMAT == 2
    assert manifest["schema"]["meta"]["format"] == "pypsa-parquet"
    assert is_record_dir(record)


def _old_layout_record(tmp_path: Path, stamp: dict) -> Path:
    record = tmp_path / "old.record"
    record.mkdir()
    manifest = {"meta": {"pypsa": {"attributes": {}}, "pypsa_app": stamp}}
    (record / "manifest.json").write_text(json.dumps(manifest))
    return record


def test_an_old_layout_record_is_a_record_dir_with_a_format_zero_stamp(
    tmp_path: Path,
) -> None:
    record = _old_layout_record(
        tmp_path,
        {
            "format": 1,
            "name": "old",
            "origin": "upload",
            "source_path": "a/old.nc",
        },
    )
    assert is_record_dir(record)
    stamp = read_stamp(record)
    assert stamp is not None
    assert stamp.format == 0
    assert (stamp.name, stamp.origin, stamp.source_path) == (
        "old",
        "upload",
        "a/old.nc",
    )


def test_a_dir_without_a_pypsa_manifest_is_no_record_dir(tmp_path: Path) -> None:
    (tmp_path / "manifest.json").write_text(json.dumps({"schema": {"meta": {}}}))
    assert not is_record_dir(tmp_path)


@pytest.mark.parametrize("snapshots", [None, range(3)])
def test_write_refuses_non_timestamp_snapshots(
    tmp_path: Path, snapshots: range | None
) -> None:
    n = pypsa.Network()
    n.add("Bus", "b")
    if snapshots is not None:
        n.set_snapshots(snapshots)
    with pytest.raises(UnprocessableError, match="timestamp snapshots"):
        write_network_record(n, tmp_path / "out.record")
    assert not (tmp_path / "out.record").exists()


def test_write_joins_the_words_of_a_custom_column_name(tmp_path: Path) -> None:
    # PyPSA-Eur's sector networks carry `energy to power ratio` on their links.
    n = _network("net")
    n.add("Bus", "c")
    n.add("Link", "l", bus0="b", bus1="c")
    n.links["energy to power ratio"] = 6.0
    n.links["tag"] = "kept"
    write_network_record(n, tmp_path / "out.record")
    assert "energy_to_power_ratio" in n.links.columns
    assert "energy to power ratio" not in n.links.columns
    assert "tag" in n.links.columns


def test_write_leaves_a_custom_column_whose_joined_name_is_taken(
    tmp_path: Path,
) -> None:
    n = _network("net")
    n.add("Bus", "c")
    n.add("Link", "l", bus0="b", bus1="c")
    n.links["a b"] = 1.0
    n.links["a_b"] = 2.0
    with pytest.raises(UnprocessableError, match="is not a name"):
        write_network_record(n, tmp_path / "out.record")


def test_write_leaves_a_custom_column_whose_joined_name_is_an_attribute(
    tmp_path: Path,
) -> None:
    # A bus has `p` as a series only, so no static column shows the name is held.
    n = _network("net")
    n.buses["p "] = 7.0
    assert "p" not in n.buses.columns
    with pytest.raises(UnprocessableError, match="is not a name"):
        write_network_record(n, tmp_path / "out.record")
    assert "p " in n.buses.columns
