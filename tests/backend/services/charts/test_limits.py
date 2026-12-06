"""The chart row limit: `require_within_row_limit` and the statistics render path."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.charts import limits
from tests.backend.services.charts.helpers import render_payload, sankey_unit_record
from tests.recordstats.fixtures import group_of

if TYPE_CHECKING:
    from pathlib import Path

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


@pytest.fixture
def one_row_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(limits, "MAX_ROWS", 1)


def test_a_statistics_chart_over_the_row_limit_is_refused(
    stats_fixtures: FixtureStore, one_row_limit: None
) -> None:
    f = stats_fixtures.get("comparison")
    query = {"metric": "installed_capacity", "groupby": ["carrier"]}

    with pytest.raises(UnprocessableError) as raised:
        render_payload("statistics", query, f.records, f.networks, "bar")

    assert raised.value.status_code == 422
    assert "rows, above the 1 limit; group or filter it further" in raised.value.detail


@pytest.mark.parametrize("other_carrier", ["AC", "DC"])
def test_sankey_row_limit_counts_carrier_pairs_instead_of_buses(
    tmp_path: Path, one_row_limit: None, other_carrier: str
) -> None:
    record = sankey_unit_record(tmp_path / "n.record", "GWh", other_carrier)
    if other_carrier == "DC":
        with pytest.raises(UnprocessableError, match="2 rows, above the 1 limit"):
            render_payload("sankey", {"threshold": 0}, [record], ["n"])
    else:
        spec = render_payload("sankey", {"threshold": 0}, [record], ["n"]).model_dump()
        assert [link["value"] for link in spec["data"]["links"]] == [1002.0]
