"""Opening a record: a cache miss, a hit, and the first views a statistic asks for."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from recordstats import clear_record_cache, open_record
from tests.helpers.bench import check_budget, measure

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.benchmark

REPEAT = 20
_CASES = ("open.miss", "open.hit", "open.first_views")
CASE_IDS: tuple[str, ...] = tuple(
    f"{case}.{scale}" for scale in ("scale", "small") for case in _CASES
)


def _enter_exit(path: Path) -> None:
    with open_record(path):
        pass


def test_miss(record_case: tuple[str, Path]) -> None:
    scale, path = record_case
    check_budget(
        measure(
            f"open.miss.{scale}",
            lambda: _enter_exit(path),
            setup=clear_record_cache,
            repeat=REPEAT,
        )
    )


def test_hit(record_case: tuple[str, Path]) -> None:
    scale, path = record_case
    _enter_exit(path)
    check_budget(measure(f"open.hit.{scale}", lambda: _enter_exit(path), repeat=REPEAT))


def test_first_views(record_case: tuple[str, Path]) -> None:
    scale, path = record_case

    def first_views() -> None:
        with open_record(path) as reader:
            output = sorted(reader.outputs)[0]
            for view in (reader.static_view("Generator"), reader.output_view(output)):
                reader.query(f"SELECT count(*) FROM {view}")

    check_budget(
        measure(
            f"open.first_views.{scale}",
            first_views,
            setup=clear_record_cache,
            repeat=REPEAT,
        )
    )
