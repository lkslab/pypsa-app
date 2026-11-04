"""The chart row limit: `require_within_row_limit` and the statistics render path."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.charts import limits
from tests.backend.services.charts.helpers import render_payload
from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
    from tests.recordstats.fixtures import FixtureStore


pytestmark = group_of("comparison")


def test_oversized_result_is_422_with_the_row_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(limits, "MAX_ROWS", 2)

    limits.require_within_row_limit(2)
    with pytest.raises(UnprocessableError) as raised:
        limits.require_within_row_limit(3)

    assert raised.value.status_code == 422
    assert raised.value.detail == (
        "the result has 3 rows, above the 2 limit; group or filter it further"
    )


def test_a_statistics_chart_over_the_row_limit_is_refused(
    stats_fixtures: FixtureStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(limits, "MAX_ROWS", 1)
    f = stats_fixtures.get("comparison")
    query = {"metric": "installed_capacity", "groupby": ["carrier"]}

    with pytest.raises(UnprocessableError) as raised:
        render_payload("statistics", query, f.records, f.networks, "bar")

    assert raised.value.status_code == 422
    assert "rows, above the 1 limit; group or filter it further" in raised.value.detail
