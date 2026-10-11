"""The grouper registry is closed, and grouper refusals."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.services.statistics.engine import compute_statistics
from pypsa_app.backend.services.statistics.groupers import GROUPERS, known_groupers
from pypsa_app.backend.services.statistics.query import (
    StatisticsQuery,
    StatisticsQueryError,
)
from tests.helpers.networks import dispatch_network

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
    write_network_record(dispatch_network(), record)
    query = StatisticsQuery(
        metric="installed_capacity", networks=["n"], groupby=[grouper]
    )
    with pytest.raises(StatisticsQueryError, match=grouper):
        compute_statistics(query, [record])
