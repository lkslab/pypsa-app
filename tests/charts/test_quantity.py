"""Amounts in notes read like the chart's own labels."""

from __future__ import annotations

import pytest

from pypsa_app.backend.services.charts.quantity import format_quantity, format_share


@pytest.mark.parametrize(
    ("value", "unit", "text"),
    [
        (4.52996e7, "MWh", "45.3 TWh"),
        (15.0, "MWh", "15 MWh"),
        (999.6, "MWh", "1 GWh"),
        (1234.0, "MWh_th", "1.23 GWh_th"),
        (1.2e6, "t_co2", "1.2 Mt CO₂"),
        (-3e6, "MWh", "-3 TWh"),
        (2.5e9, "EUR", "2.5 bn EUR"),
        (450.0, "EUR", "450 EUR"),
        (12345.0, None, "12.3 k"),
    ],
)
def test_an_amount_takes_the_prefix_its_size_needs(
    value: float, unit: str | None, text: str
) -> None:
    assert format_quantity(value, unit) == text


def test_a_share_prints_without_trailing_zeros() -> None:
    assert [format_share(s) for s in (0.02, 0.1, 0.005)] == ["2%", "10%", "0.5%"]
