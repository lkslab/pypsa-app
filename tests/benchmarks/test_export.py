"""Exporting a record back to netCDF."""

from __future__ import annotations

import gc
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.services.networks.export import export_netcdf
from tests.helpers.bench import check_budget, measure

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.benchmark

REPEATS = {"scale": 3, "small": 10}
CASE_IDS: tuple[str, ...] = tuple(f"export.nc.{scale}" for scale in REPEATS)


def test_export_nc(record_case: tuple[str, Path]) -> None:
    scale, path = record_case
    written: list[Path] = []

    def export() -> None:
        written.append(export_netcdf(path))

    try:
        # A built network is a reference cycle: collect the last one before the
        # next build, or two ~10 GB scale networks are alive at once.
        timing = measure(
            f"export.nc.{scale}", export, setup=gc.collect, repeat=REPEATS[scale]
        )
    finally:
        for file in written:
            file.unlink(missing_ok=True)
    check_budget(timing)
