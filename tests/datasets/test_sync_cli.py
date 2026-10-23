"""`scripts/sync_datasets.py`: the store against the pinned fork, read-only."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from scripts import sync_datasets
from tests.helpers.datasets import CONFIG_YAML, VERSIONS_CSV, write_dataset

if TYPE_CHECKING:
    from pathlib import Path

    import pytest


def _checkout(tmp_path: Path) -> Path:
    root = tmp_path / "fork"
    (root / "data").mkdir(parents=True)
    (root / "config").mkdir()
    (root / "data" / "versions.csv").write_text(VERSIONS_CSV)
    (root / "config" / "config.default.yaml").write_text(CONFIG_YAML)
    return root


def test_rows_from_a_checkout_fetch_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_dataset("osm", "0.7")
    code = sync_datasets.main(["--from-checkout", str(_checkout(tmp_path)), "--json"])
    assert code == 0
    rows = {r["dataset"]: r for r in json.loads(capsys.readouterr().out)["rows"]}
    assert rows["osm"]["status"] == "present"
    assert rows["corine"] == {
        "dataset": "corine",
        "version": "v18_5",
        "status": "missing",
        "bytes": 0,
        "detail": "",
    }
    assert rows["cell_capacity_factor"]["version"] == "europe-2013-sarah3-era5"


def test_a_cutout_asks_for_that_version(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sync_datasets.main(
        [
            "--from-checkout",
            str(_checkout(tmp_path)),
            "--json",
            "--datasets",
            "cell_capacity_factor",
            "--cutout",
            "europe-2018-era5",
            "--cutout",
            "europe-2021-era5",
        ]
    )
    rows = json.loads(capsys.readouterr().out)["rows"]
    assert [r["version"] for r in rows] == ["europe-2018-era5", "europe-2021-era5"]
