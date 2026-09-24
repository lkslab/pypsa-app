"""`resample` on a statistic: a coarser time axis, refused where there is none."""

from types import SimpleNamespace

import pandas as pd
import pytest

from pypsa_app.backend.services.networks import statistics as statistics_module
from pypsa_app.backend.services.networks.statistics import (
    StatisticResampleError,
    get_statistics,
)


@pytest.fixture
def per_snapshot(monkeypatch: pytest.MonkeyPatch) -> pd.DataFrame:
    """A fake network service whose energy_balance is hourly for a day, and
    whose installed_capacity has no time axis."""
    snapshots = pd.date_range("2024-01-01", periods=24, freq="h")
    hourly = pd.DataFrame(
        [[float(h) for h in range(24)], [1.0] * 24],
        index=["wind", "gas"],
        columns=snapshots,
    )
    stats = SimpleNamespace(
        energy_balance=lambda **_k: hourly,
        installed_capacity=lambda **_k: pd.Series({"wind": 5.0}),
    )
    service = SimpleNamespace(n=SimpleNamespace(statistics=stats))
    monkeypatch.setattr(
        statistics_module, "load_network_service", lambda *_a, **_k: service
    )
    # The fake path is no record; the results guard is another test's subject.
    monkeypatch.setattr(statistics_module, "has_results", lambda _p: True)
    return hourly


def test_resample_averages_each_bin(per_snapshot: pd.DataFrame) -> None:
    frame = get_statistics(["x"], "energy_balance", {}, resample="6h")

    assert len(frame["columns"]) == 4
    assert frame["columns_kind"] == "datetime"
    # Rows keep their order: wind first.
    wind = frame["data"][0]
    assert wind[0] == pytest.approx(per_snapshot.loc["wind"].iloc[:6].mean())


def test_resample_of_a_statistic_without_a_time_axis_is_refused(
    per_snapshot: pd.DataFrame,
) -> None:
    with pytest.raises(StatisticResampleError, match="no time axis"):
        get_statistics(["x"], "installed_capacity", {}, resample="D")


def test_no_resample_leaves_the_axis_alone(per_snapshot: pd.DataFrame) -> None:
    frame = get_statistics(["x"], "energy_balance", {})

    assert len(frame["columns"]) == 24
