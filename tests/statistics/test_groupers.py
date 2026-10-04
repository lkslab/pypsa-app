"""The `sector` grouper on the eur validator's bus carriers, and grouper refusals."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.services.record import write_network_record
from pypsa_app.backend.services.statistics.engine import compute_statistics
from pypsa_app.backend.services.statistics.groupers import (
    GROUPERS,
    SECTOR_TABLE,
    known_groupers,
)
from pypsa_app.backend.services.statistics.query import (
    StatisticsQuery,
    StatisticsQueryError,
)
from tests.helpers.networks import dispatch_network

if TYPE_CHECKING:
    from pathlib import Path

    from tests.statistics.fixtures import FixtureStore

EXPECTED_SECTOR = {
    "AC": "electricity",
    "low voltage": "electricity",
    "battery": "electricity",
    "EV battery": "electricity",
    "home battery": "electricity",
    "rural heat": "heat",
    "urban central heat": "heat",
    "H2": "hydrogen",
    "gas": "gas",
    "biogas": "gas",
    "gas for industry": "gas",
    "co2": "carbon",
    "co2 stored": "carbon",
    "co2 sequestered": "carbon",
    "oil": "fuels",
    "methanol": "fuels",
    "NH3": "fuels",
    "kerosene for aviation": "fuels",
    "naphtha for industry": "fuels",
    "solid biomass": "other",
    "process emissions": "other",
    "rural water tanks": "other",
}


def sector_of(bus_carrier: str) -> str:
    """The table applied in plain Python: first matching pattern, else other."""
    for pattern, sector in SECTOR_TABLE:
        if re.search(pattern, bus_carrier):
            return sector
    return "other"


def test_registry_is_closed() -> None:
    assert known_groupers() == [
        "bus",
        "bus_carrier",
        "carrier",
        "country",
        "location",
        "name",
        "sector",
        "unit",
    ]
    assert set(GROUPERS) == set(known_groupers())


def test_sector_maps_the_eur_validators_bus_carriers(
    stats_fixtures: FixtureStore,
) -> None:
    fixture = stats_fixtures.get("eur_validator")
    query = StatisticsQuery(
        metric="optimal_capacity",
        networks=fixture.networks,
        groupby=["bus_carrier", "sector"],
        filters={"at_port": "all"},
        drop_zero=False,
    )
    frame = compute_statistics(query, fixture.records).frame
    carriers = set(frame["bus_carrier"])
    assert len(carriers) > 20
    for _, row in frame[["bus_carrier", "sector"]].drop_duplicates().iterrows():
        assert row["sector"] == sector_of(row["bus_carrier"]), row["bus_carrier"]
    seen = dict(zip(frame["bus_carrier"], frame["sector"], strict=True))
    for carrier, sector in EXPECTED_SECTOR.items():
        if carrier in seen:
            assert seen[carrier] == sector, carrier
    assert {"electricity", "heat", "hydrogen", "gas", "carbon", "other"} <= set(
        frame["sector"]
    )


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
