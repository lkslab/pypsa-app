"""Serialization utilities for converting data structures to JSON"""

import math
from typing import Any, Literal, NotRequired, TypedDict, cast

import pandas as pd


class SerializedDataFrame(TypedDict):
    """The "tight"-shaped payload serialize_df emits.

    `carriers` and `notes` are what a statistics answer adds beside the
    frame: the distinct values of its carrier level, and what was done to
    the rows (carriers dropped or summed into groups) before serializing.
    """

    index: list[list[str]]
    columns: list[list[str]]
    data: list[list[float | str | None]]
    columns_kind: Literal["datetime", "category"]
    carriers: NotRequired[list[str]]
    notes: NotRequired[list[str]]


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


def _label(value: Any) -> str:
    """One index or column level as a string. Timestamps go out as ISO."""
    if isinstance(value, pd.Timestamp):
        return cast("str", value.isoformat())
    return str(value)


def _labels(values: Any) -> list[list[str]]:
    """Index/column entries as lists of levels, so a MultiIndex survives transport.

    A flat label becomes a one-element list. The client joins the levels it wants
    and reads the last one as the carrier, which is why it must not have to parse
    a stringified Python tuple back apart.
    """
    return [
        [_label(part) for part in (value if isinstance(value, tuple) else (value,))]
        for value in values
    ]


def _cell(value: Any) -> float | str | None:
    """A data cell as JSON-safe. NaN and inf are null, since JSON has neither."""
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return None if is_nonfinite_float(number) else number


def serialize_df(data: pd.DataFrame | pd.Series) -> SerializedDataFrame:
    """Convert a DataFrame or Series to a JSON-serializable payload.

    Shaped like pandas' "tight" orient, minus the level names nothing reads.
    ``columns_kind`` is the one thing the client cannot infer: whether the columns
    are snapshots or categories decides whether it draws a time axis, and sniffing
    the labels for something date-shaped guesses wrong on real category names.
    """
    if isinstance(data, pd.Series):
        data = data.to_frame("value")
    elif not isinstance(data, pd.DataFrame):
        msg = f"Expected DataFrame or Series, got {type(data)}"
        raise TypeError(msg)

    tight = data.to_dict(orient="tight")
    return {
        "index": _labels(tight["index"]),
        "columns": _labels(tight["columns"]),
        "data": [[_cell(v) for v in row] for row in tight["data"]],
        "columns_kind": (
            "datetime" if isinstance(data.columns, pd.DatetimeIndex) else "category"
        ),
    }


def sanitize_metadata(data: Any) -> Any:
    """Recursively sanitize metadata to be JSON-compatible (removes inf/nan)"""
    if isinstance(data, dict):
        return {k: sanitize_metadata(v) for k, v in data.items()}
    if isinstance(data, list):
        return [sanitize_metadata(item) for item in data]
    if is_nonfinite_float(data):
        return None
    return data
