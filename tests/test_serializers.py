"""The statistics wire format.

The client draws from these three keys alone, so the shape is the contract: a
MultiIndex arrives as lists of levels (not a stringified Python tuple to be
regex-parsed back apart), and columns say whether they are snapshots.
"""

import numpy as np
import pandas as pd

from pypsa_app.backend.utils.serializers import serialize_df


def test_a_flat_frame_keeps_one_level_per_label() -> None:
    df = pd.DataFrame({"a": [1.0, 2.0]}, index=["coal", "wind"])

    payload = serialize_df(df)

    assert payload["index"] == [["coal"], ["wind"]]
    assert payload["columns"] == [["a"]]
    assert payload["data"] == [[1.0], [2.0]]
    assert payload["columns_kind"] == "category"


def test_a_multiindex_arrives_as_its_levels() -> None:
    index = pd.MultiIndex.from_tuples([("Generator", "coal"), ("Generator", "wind")])
    df = pd.DataFrame({"value": [3.0, 4.0]}, index=index)

    payload = serialize_df(df)

    assert payload["index"] == [["Generator", "coal"], ["Generator", "wind"]]


def test_datetime_columns_are_iso_and_declared_as_such() -> None:
    columns = pd.DatetimeIndex(["2026-01-01 00:00", "2026-01-01 01:00"])
    df = pd.DataFrame([[1.0, 2.0]], index=["coal"], columns=columns)

    payload = serialize_df(df)

    assert payload["columns_kind"] == "datetime"
    assert payload["columns"] == [["2026-01-01T00:00:00"], ["2026-01-01T01:00:00"]]


def test_a_series_becomes_a_one_column_frame() -> None:
    series = pd.Series([1.5, 2.5], index=["coal", "wind"])

    payload = serialize_df(series)

    assert payload["columns"] == [["value"]]
    assert payload["index"] == [["coal"], ["wind"]]
    assert payload["data"] == [[1.5], [2.5]]


def test_nan_and_inf_become_null_since_json_has_neither() -> None:
    df = pd.DataFrame({"a": [np.nan, np.inf, 1.0]})

    payload = serialize_df(df)

    assert payload["data"] == [[None], [None], [1.0]]


def test_a_multiindex_series_keeps_both_levels() -> None:
    index = pd.MultiIndex.from_tuples([("Generator", "coal"), ("Link", "H2")])
    series = pd.Series([1.0, 2.0], index=index)

    payload = serialize_df(series)

    assert payload["index"] == [["Generator", "coal"], ["Link", "H2"]]
