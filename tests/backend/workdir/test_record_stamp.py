"""The conversion stamp's currency, written at conversion and read back."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pypsa

from pypsa_app.backend.workdir.record import convert_to_record, read_stamp

if TYPE_CHECKING:
    from pathlib import Path


def _convert(tmp_path: Path, currency: str | None) -> Path:
    n = pypsa.Network(name="net")
    n.add("Bus", "b")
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
