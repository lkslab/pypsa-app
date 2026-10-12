"""JSON-safety helpers shared by the statistics and chart services.

Neither NaN nor inf survives a JSON round trip, so both collapse to ``None``
before a payload leaves the process.
"""

import numpy as np

from pypsa_app.backend.utils.serializers import clean_float, is_nonfinite_float


def test_is_nonfinite_float_is_true_for_nan_and_inf() -> None:
    assert is_nonfinite_float(float("nan"))
    assert is_nonfinite_float(float("inf"))
    assert is_nonfinite_float(float("-inf"))


def test_is_nonfinite_float_is_false_for_finite_values_and_non_floats() -> None:
    assert not is_nonfinite_float(1.0)
    assert not is_nonfinite_float(0)
    assert not is_nonfinite_float("nan")
    assert not is_nonfinite_float(None)


def test_clean_float_passes_finite_numbers_through() -> None:
    assert clean_float(1) == 1.0
    assert clean_float(1.5) == 1.5


def test_clean_float_maps_none_and_nonfinite_to_none() -> None:
    assert clean_float(None) is None
    assert clean_float(np.nan) is None
    assert clean_float(float("inf")) is None
    assert clean_float(float("-inf")) is None


def test_clean_float_maps_unconvertible_values_to_none() -> None:
    assert clean_float("not-a-number") is None
    assert clean_float(object()) is None
