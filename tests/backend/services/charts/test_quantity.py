"""`tests/fixtures/quantities.json` against the Python quantity formatter."""

import json
from pathlib import Path
from typing import Any

import pytest

from pypsa_app.backend.services.charts.quantity import (
    format_number,
    format_quantity,
    scale_for,
)

FIXTURES: dict[str, Any] = json.loads(
    (Path(__file__).parents[3] / "fixtures" / "quantities.json").read_text()
)


@pytest.mark.parametrize(
    "row", FIXTURES["quantities"], ids=lambda r: f"{r['value']} {r['unit']}"
)
def test_format_quantity(row: dict[str, Any]) -> None:
    value = float(row["value"])
    assert format_quantity(value, row["unit"]) == row["expected"]
    if not row["unit"]:
        assert format_number(value) == row["expected"]


@pytest.mark.parametrize(
    "row", FIXTURES["axis"], ids=lambda r: f"{r['maxAbs']} {r['unit']}"
)
def test_scale_for(row: dict[str, Any]) -> None:
    divisor, unit = scale_for(row["maxAbs"], row["unit"])
    assert divisor == pytest.approx(row["divisor"])
    assert unit == row["scaledUnit"]


def test_numpy_scalars_format_like_floats() -> None:
    import numpy as np

    assert format_number(np.float64(1.5)) == "1.5"  # type: ignore[arg-type]
    assert format_quantity(np.float64(1234.5), "MW") == format_quantity(1234.5, "MW")  # type: ignore[arg-type]
