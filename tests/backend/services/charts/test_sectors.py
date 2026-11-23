"""The sector vocabulary: names placed by exact and substring rules."""

from __future__ import annotations

from typing import get_args

import pytest

from pypsa_app.backend.schemas.charts import Sector
from pypsa_app.backend.services.charts.sectors import (
    SECTORS,
    member_sector,
    sector_of,
)


@pytest.mark.parametrize(
    ("name", "sector"),
    [
        ("AC", "Power"),
        ("heat", "Heat"),
        ("H2", "Hydrogen"),
        ("gas", "Fuels"),
        ("co2", "Carbon"),
        ("H2 Electrolysis", "Hydrogen"),
        ("heat pump", "Heat"),
        ("OCGT", "Power"),
    ],
)
def test_sector_of(name: str, sector: str) -> None:
    assert sector_of(name) == sector


def test_sector_of_unsure_is_none() -> None:
    assert sector_of("unknown") is None


def test_member_sector_prefers_the_carrier() -> None:
    assert member_sector("heat pump", "AC") == "Heat"
    assert member_sector("unknown", "H2") == "Hydrogen"
    assert member_sector("unknown", None) == "Other"


def test_sectors_follow_the_literal_without_other() -> None:
    assert (*SECTORS, "Other") == get_args(Sector)
