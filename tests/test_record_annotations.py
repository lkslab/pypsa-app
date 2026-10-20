"""Annotations beside a record's manifest, and the state token caches key on."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pypsa
import pytest

from pypsa_app.backend.kernel.record import (
    ANNOTATIONS_DIR,
    convert_to_record,
    read_annotation,
    record_state,
    record_version,
    write_annotation,
    write_network_record,
)
from tests.helpers.networks import sited_network

if TYPE_CHECKING:
    from pathlib import Path


def _record(tmp_path: Path) -> Path:
    dest = tmp_path / "rec"
    write_network_record(sited_network(), dest)
    return dest


def test_round_trip_and_missing_kind(tmp_path: Path) -> None:
    record = _record(tmp_path)
    assert read_annotation(record, "sectors") is None
    write_annotation(record, "sectors", {"format": 1, "sectors": {"AC": "Power"}})
    assert read_annotation(record, "sectors") == {
        "format": 1,
        "sectors": {"AC": "Power"},
    }
    assert read_annotation(record, "names") is None
    assert sorted(p.name for p in (record / ANNOTATIONS_DIR).iterdir()) == [
        "sectors.json"
    ]


def test_state_moves_with_an_annotation_and_the_version_does_not(
    tmp_path: Path,
) -> None:
    record = _record(tmp_path)
    version = record_version(record)
    assert record_state(record) == version
    write_annotation(record, "sectors", {"format": 1})
    assert record_version(record) == version
    assert record_state(record).startswith(f"{version}:sectors=")
    before = record_state(record)
    target = record / ANNOTATIONS_DIR / "sectors.json"
    stat = target.stat()
    os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    assert record_state(record) != before
    # a stray file of another suffix is no annotation
    (record / ANNOTATIONS_DIR / "notes.txt").write_text("x")
    assert record_state(record) == record_state(record)
    assert "notes" not in record_state(record)


def test_a_malformed_annotation_reads_as_none(tmp_path: Path) -> None:
    record = _record(tmp_path)
    (record / ANNOTATIONS_DIR).mkdir()
    (record / ANNOTATIONS_DIR / "sectors.json").write_text("[1, 2]")
    assert read_annotation(record, "sectors") is None
    (record / ANNOTATIONS_DIR / "sectors.json").write_text("{not json")
    assert read_annotation(record, "sectors") is None


def test_the_kind_is_a_short_word(tmp_path: Path) -> None:
    record = _record(tmp_path)
    with pytest.raises(ValueError, match="annotation kind"):
        write_annotation(record, "../manifest", {})
    with pytest.raises(ValueError, match="annotation kind"):
        read_annotation(record, "Sectors")


def test_a_reconversion_drops_the_annotation(tmp_path: Path) -> None:
    source = tmp_path / "net.nc"
    sited_network().export_to_netcdf(source)
    dest = tmp_path / "net.record"

    def convert(*, replace: bool) -> None:
        convert_to_record(
            source,
            dest,
            staging_root=tmp_path / "staging",
            origin="converted",
            source_path="net.nc",
            run_id=None,
            display_name="net",
            replace=replace,
        )

    convert(replace=False)
    write_annotation(dest, "sectors", {"format": 1})
    assert read_annotation(dest, "sectors") is not None
    n = pypsa.Network(source)
    n.add("Carrier", "extra")
    n.export_to_netcdf(source)
    convert(replace=True)
    assert read_annotation(dest, "sectors") is None
