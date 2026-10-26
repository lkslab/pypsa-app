"""The chart layer letters pypsa's `currency` placeholder with the records' currency."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.kernel.record import RECORD_FORMAT
from pypsa_app.backend.services.charts.currency import priced, records_currency

if TYPE_CHECKING:
    from pathlib import Path


def _record(
    root: Path, name: str, currency: str | None, *, stamped: bool = True
) -> Path:
    """A directory with just the manifest a stamp read needs."""
    record = root / f"{name}.record"
    record.mkdir()
    meta: dict[str, object] = {}
    if stamped:
        meta["pypsa_app"] = {
            "format": RECORD_FORMAT,
            "name": name,
            "origin": "converted",
            "currency": currency,
        }
    (record / "manifest.json").write_text(json.dumps({"meta": meta}))
    return record


def test_records_currency_is_the_one_every_stamp_names(tmp_path: Path) -> None:
    eur = _record(tmp_path, "a", "EUR")
    eur2 = _record(tmp_path, "b", "EUR")
    usd = _record(tmp_path, "c", "USD")
    none = _record(tmp_path, "d", None)
    raw = _record(tmp_path, "e", None, stamped=False)
    assert records_currency([eur, eur2]) == "EUR"
    assert records_currency([eur, usd]) is None
    assert records_currency([eur, none]) is None
    assert records_currency([eur, raw]) is None
    assert records_currency([]) is None


@pytest.mark.parametrize(
    ("unit", "lettered"),
    [
        ("currency", "EUR"),
        ("currency / MWh", "EUR / MWh"),
        ("currency/MW", "EUR/MW"),
        ("MWh", "MWh"),
        (None, None),
    ],
)
def test_priced_letters_the_placeholder_alone(
    tmp_path: Path, unit: str | None, lettered: str | None
) -> None:
    assert priced(unit, [_record(tmp_path, "a", "EUR")]) == lettered


def test_priced_keeps_the_placeholder_when_the_records_disagree(
    tmp_path: Path,
) -> None:
    records = [_record(tmp_path, "a", "EUR"), _record(tmp_path, "b", "USD")]
    assert priced("currency", records) == "currency"
    assert priced("currency", [_record(tmp_path, "c", None)]) == "currency"
