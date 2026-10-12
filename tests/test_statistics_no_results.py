"""A results-based statistic of an unsolved network is refused, not all-NaN.

An unsolved network has every snapshot and no dispatch, so `n.statistics`
answers `supply` or `withdrawal` with a table of missing values that reads
like a data problem. The service names the cause instead, per key in a
batch, and still answers what an unsolved network can.
"""

from pathlib import Path

import pytest

from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.services.networks.statistics import (
    NoResultsError,
    get_statistics,
    get_statistics_batch,
)
from pypsa_app.backend.settings import settings
from tests.helpers.networks import dispatch_network, solved

pytestmark = pytest.mark.prefect


@pytest.fixture
def unsolved(app_factory) -> Path:
    app_factory()
    record = settings.data_dir_path / "records" / "unsolved"
    record.parent.mkdir(parents=True, exist_ok=True)
    write_network_record(dispatch_network(), record)
    return record


@pytest.fixture
def solved_record(app_factory) -> Path:
    app_factory()
    record = settings.data_dir_path / "records" / "solved"
    record.parent.mkdir(parents=True, exist_ok=True)
    write_network_record(solved(dispatch_network()), record)
    return record


def test_a_results_statistic_of_an_unsolved_network_is_refused(unsolved: Path) -> None:
    with pytest.raises(NoResultsError, match="never solved"):
        get_statistics([str(unsolved)], "withdrawal", {"bus_carrier": "AC"})


def test_installed_capacity_of_an_unsolved_network_is_answered(unsolved: Path) -> None:
    frame = get_statistics([str(unsolved)], "installed_capacity", {})

    assert frame["index"]


def test_the_batch_names_the_cause_per_key(unsolved: Path) -> None:
    results = get_statistics_batch(
        [str(unsolved)],
        [
            {"key": "cap", "statistic": "installed_capacity", "parameters": {}},
            {"key": "gas", "statistic": "withdrawal", "parameters": {}},
        ],
    )

    assert "ok" in results["cap"]
    assert "never solved" in results["gas"]["error"]


def test_a_solved_record_answers_the_dispatch(solved_record: Path) -> None:
    frame = get_statistics(
        [str(solved_record)],
        "withdrawal",
        {"groupby": "carrier", "aggregate_time": False},
        resample="3h",
    )

    assert frame["columns_kind"] == "datetime"
    assert any(v is not None for row in frame["data"] for v in row)
