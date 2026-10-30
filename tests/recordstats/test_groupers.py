"""The grouper registry is closed, and grouper refusals."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from recordstats.engine import compute_statistics
from recordstats.errors import StatisticsQueryError
from recordstats.groupers import GROUPERS, known_groupers
from recordstats.query import StatisticsQuery
from tests.recordstats.networks import dispatch_network, write_record_dir

if TYPE_CHECKING:
    from pathlib import Path


def test_registry_is_closed() -> None:
    assert known_groupers() == [
        "bus",
        "bus_carrier",
        "carrier",
        "country",
        "location",
        "name",
        "unit",
    ]
    assert set(GROUPERS) == set(known_groupers())


@pytest.mark.parametrize("grouper", ["country"])
def test_a_grouper_the_buses_cannot_answer_is_refused(
    tmp_path: Path, grouper: str
) -> None:
    record = tmp_path / "record"
    write_record_dir(dispatch_network(), record)
    query = StatisticsQuery(
        metric="installed_capacity", networks=["n"], groupby=[grouper]
    )
    with pytest.raises(StatisticsQueryError, match=grouper):
        compute_statistics(query, [record])
