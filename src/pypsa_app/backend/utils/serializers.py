"""Serialization utilities for converting data structures to JSON"""

import math
from typing import Any

import pandas as pd


def is_nonfinite_float(value: Any) -> bool:
    """True for a NaN or inf float, neither of which JSON can represent."""
    return isinstance(value, float) and (math.isnan(value) or math.isinf(value))


def clean_float(value: Any) -> float | None:
    """`value` as a JSON-safe float, `None` for anything null, NaN or inf."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if is_nonfinite_float(number) else number


def sanitize_metadata(data: Any) -> Any:
    """Recursively sanitize metadata to be JSON-compatible (removes inf/nan)"""
    if isinstance(data, dict):
        return {k: sanitize_metadata(v) for k, v in data.items()}
    if isinstance(data, list):
        return [sanitize_metadata(item) for item in data]
    if is_nonfinite_float(data):
        return None
    return data
