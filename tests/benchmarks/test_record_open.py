"""Opening a record: the bare open, the SQL door warm and cold, the first views."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.kernel.record import open_record
from pypsa_app.backend.kernel.record_views import _ported_network, record_sql
from tests.helpers.bench import check_budget, measure

if TYPE_CHECKING:
    from pathlib import Path

pytestmark = pytest.mark.benchmark

REPEAT = 20
_CASES = ("open.open_record", "open.record_sql.warm", "open.record_sql.cold")
CASE_IDS: tuple[str, ...] = tuple(
    f"{case}.{scale}"
    for scale in ("scale", "small")
    for case in (*_CASES, "open.first_views")
)


@pytest.fixture(params=["scale", "small"])
def record_case(
    request: pytest.FixtureRequest,
) -> tuple[str, Path]:
    fixture = f"{request.param}_record_path"
    return request.param, request.getfixturevalue(fixture)


def test_open_record(record_case: tuple[str, Path]) -> None:
    scale, path = record_case
    held = []

    def close() -> None:
        while held:
            held.pop().con.close()

    timing = measure(
        f"open.open_record.{scale}",
        lambda: held.append(open_record(path)),
        setup=close,
        repeat=REPEAT,
    )
    close()
    check_budget(timing)


def _enter_exit(path: Path) -> None:
    with record_sql(path):
        pass


def test_record_sql_warm(record_case: tuple[str, Path]) -> None:
    scale, path = record_case
    check_budget(
        measure(
            f"open.record_sql.warm.{scale}",
            lambda: _enter_exit(path),
            repeat=REPEAT,
        )
    )


def test_record_sql_cold(record_case: tuple[str, Path]) -> None:
    scale, path = record_case
    check_budget(
        measure(
            f"open.record_sql.cold.{scale}",
            lambda: _enter_exit(path),
            setup=_ported_network.cache_clear,
            repeat=REPEAT,
        )
    )


def test_first_views(record_case: tuple[str, Path]) -> None:
    scale, path = record_case

    def first_views() -> None:
        with record_sql(path) as sql:
            output = sorted(sql.outputs)[0]
            for view in (sql.static("Generator"), sql.output(output)):
                sql.con.execute(f"SELECT count(*) FROM {view}").fetchall()

    check_budget(measure(f"open.first_views.{scale}", first_views, repeat=REPEAT))
