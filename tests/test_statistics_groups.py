"""`drop` and `groups` on a statistic: rows summed by carrier, the rest folded
or dropped, the carrier level reported, and refused where there is none."""

from types import SimpleNamespace

import pandas as pd
import pytest

from pypsa_app.backend.services.networks import statistics as statistics_module
from pypsa_app.backend.services.networks.statistics import (
    StatisticGroupsError,
    get_statistics,
)

SNAPSHOTS = pd.date_range("2024-01-01", periods=4, freq="h")


@pytest.fixture
def by_carrier(monkeypatch: pytest.MonkeyPatch) -> pd.DataFrame:
    """A fake service whose withdrawal is a component x network x carrier
    frame over four hours, and whose installed_capacity has no carrier level."""
    index = pd.MultiIndex.from_tuples(
        [
            ("Link", "a", "CCGT"),
            ("Link", "a", "gas boiler"),
            ("Link", "a", "gas pipeline"),
            ("Link", "a", "SMR"),
            ("Link", "b", "CCGT"),
            ("Link", "b", "gas boiler"),
            ("Generator", "a", "gas"),
        ],
        names=["component", "network", "carrier"],
    )
    frame = pd.DataFrame(
        [
            [10.0, 20.0, 30.0, 40.0],
            [1.0, 1.0, 1.0, 1.0],
            [5.0, 5.0, 5.0, 5.0],
            [0.001, 0.001, 0.001, 0.001],
            [2.0, 4.0, 6.0, 8.0],
            [3.0, 3.0, 3.0, 3.0],
            [0.0, 0.0, 0.0, 0.0],
        ],
        index=index,
        columns=SNAPSHOTS,
    )
    stats = SimpleNamespace(
        withdrawal=lambda **_k: frame,
        installed_capacity=lambda **_k: pd.Series(
            {"b0": 5.0}, name="value"
        ).rename_axis("bus"),
    )
    service = SimpleNamespace(n=SimpleNamespace(statistics=stats))
    monkeypatch.setattr(
        statistics_module, "load_network_service", lambda *_a, **_k: service
    )
    monkeypatch.setattr(statistics_module, "has_results", lambda _p: True)
    return frame


def test_groups_sum_rows_by_carrier_and_keep_the_other_levels(
    by_carrier: pd.DataFrame,
) -> None:
    answer = get_statistics(
        ["x", "y"],
        "withdrawal",
        {},
        groups={"Power": ["CCGT"], "Heat": ["gas boiler", "not here"]},
    )

    assert answer["index"] == [
        ["Link", "a", "Power"],
        ["Link", "a", "Heat"],
        ["Link", "a", "other"],
        ["Link", "b", "Power"],
        ["Link", "b", "Heat"],
        ["Generator", "a", "other"],
    ]
    assert answer["data"][0] == [10.0, 20.0, 30.0, 40.0]
    # The pipeline and SMR that no group lists carry 13% of the total: kept.
    assert answer["data"][2] == pytest.approx([5.001] * 4)
    assert answer["carriers"] == ["Heat", "Power", "other"]
    assert answer["notes"] == [
        (
            "other holds the 3 carriers no group lists (SMR, gas, gas pipeline): "
            "12.8% of the total"
        )
    ]


def test_a_sliver_of_ungrouped_carriers_is_dropped_and_named(
    by_carrier: pd.DataFrame,
) -> None:
    answer = get_statistics(
        ["x"],
        "withdrawal",
        {},
        groups={"Power": ["CCGT"], "Heat": ["gas boiler"], "Pipes": ["gas pipeline"]},
    )

    assert [row[2] for row in answer["index"]] == [
        "Power",
        "Heat",
        "Pipes",
        "Power",
        "Heat",
    ]
    assert answer["notes"] == [
        "2 carriers no group lists dropped (SMR, gas): 0.0% of the total"
    ]


def test_drop_leaves_rows_out_before_grouping_and_resample_follows(
    by_carrier: pd.DataFrame,
) -> None:
    answer = get_statistics(
        ["x"],
        "withdrawal",
        {},
        resample="2h",
        drop=["gas pipeline", "gas", "never there"],
        groups={"Power": ["CCGT"], "Heat": ["gas boiler"], "Hydrogen": ["SMR"]},
    )

    assert [row[2] for row in answer["index"]] == [
        "Power",
        "Heat",
        "Hydrogen",
        "Power",
        "Heat",
    ]
    assert len(answer["columns"]) == 2
    assert answer["data"][0] == [15.0, 35.0]
    assert answer["notes"] == ["dropped: gas, gas pipeline"]


def test_the_carrier_level_is_reported_without_groups(by_carrier: pd.DataFrame) -> None:
    answer = get_statistics(["x"], "withdrawal", {})

    assert answer["carriers"] == ["CCGT", "SMR", "gas", "gas boiler", "gas pipeline"]
    assert "notes" not in answer


def test_groups_and_drop_need_a_carrier_level(by_carrier: pd.DataFrame) -> None:
    with pytest.raises(StatisticGroupsError, match="groups needs rows grouped by"):
        get_statistics(["x"], "installed_capacity", {}, groups={"a": ["b0"]})
    with pytest.raises(StatisticGroupsError, match="drop needs rows grouped by"):
        get_statistics(["x"], "installed_capacity", {}, drop=["b0"])
    plain = get_statistics(["x"], "installed_capacity", {})
    assert "carriers" not in plain
