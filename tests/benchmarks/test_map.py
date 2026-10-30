"""The map's services on a record: geo, a static value read, a stepped value read."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.services.map.geo import network_map
from pypsa_app.backend.services.map.values import network_source_values
from tests.helpers.bench import check_budget, measure

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

pytestmark = pytest.mark.benchmark

REPEAT = 20
_CASES = ("map.geo", "map.values.static", "map.values.stepped")
CASE_IDS: tuple[str, ...] = tuple(
    f"{case}.{scale}" for scale in ("scale", "small") for case in _CASES
)


def _run(case: str, scale: str, call: Callable[[], object]) -> None:
    check_budget(measure(f"{case}.{scale}", call, setup=None, repeat=REPEAT))


def test_geo(record_case: tuple[str, Path]) -> None:
    scale, path = record_case
    _run("map.geo", scale, lambda: network_map(path, None))


def test_values_static(record_case: tuple[str, Path]) -> None:
    scale, path = record_case
    _run(
        "map.values.static",
        scale,
        lambda: network_source_values(
            path, None, "bus", "s:optimal_capacity", step=None, start=None, end=None
        ),
    )


def test_values_stepped(record_case: tuple[str, Path]) -> None:
    scale, path = record_case
    _run(
        "map.values.stepped",
        scale,
        lambda: network_source_values(
            path, None, "bus", "s:energy_balance", step="W", start=None, end=None
        ),
    )
