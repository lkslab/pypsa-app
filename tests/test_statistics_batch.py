"""The batch statistics endpoint and its per-spec failure isolation.

A report mounts a dozen blocks at once, so the batch is what keeps that one task.
The thing worth guarding is that a spec the network cannot answer comes back as
an error under its own key instead of losing the other eleven results.
"""

from pathlib import Path

import pytest

from pypsa_app.backend.services.networks.statistics import get_statistics_batch
from pypsa_app.backend.settings import settings


@pytest.fixture
def stored_record(app_factory, make_record) -> Path:
    """The sample network as a record under the dir paths are validated against."""
    app_factory()
    return make_record(settings.data_dir_path / "records" / "sample")


def test_one_bad_spec_does_not_lose_the_others(stored_record: Path) -> None:
    results = get_statistics_batch(
        [str(stored_record)],
        [
            {"key": "good", "statistic": "installed_capacity", "parameters": {}},
            {"key": "bad", "statistic": "capex", "parameters": {"no_such_kwarg": 1}},
        ],
    )

    assert set(results) == {"good", "bad"}
    assert "ok" in results["good"]
    assert "error" in results["bad"]


def test_the_result_is_keyed_by_the_caller_s_keys(stored_record: Path) -> None:
    results = get_statistics_batch(
        [str(stored_record)],
        [
            {"key": "block-1", "statistic": "installed_capacity", "parameters": {}},
            {"key": "block-2", "statistic": "optimal_capacity", "parameters": {}},
        ],
    )

    assert list(results) == ["block-1", "block-2"]
    assert results["block-1"]["ok"]["columns_kind"] == "category"


def test_a_bus_name_as_bus_carrier_names_the_bus_s_carrier(stored_record: Path) -> None:
    """The analyst passed `co2 atmosphere` (a bus) where `co2` (its carrier) was
    meant; the error must say so, not only that the value is unknown."""
    results = get_statistics_batch(
        [str(stored_record)],
        [
            {
                "key": "bus-name",
                "statistic": "installed_capacity",
                "parameters": {"bus_carrier": "b0"},
            },
        ],
    )

    error = results["bus-name"]["error"]
    assert "'b0' is a bus, not a carrier; its carrier is 'AC'" in error


def test_an_unknown_bus_carrier_lists_the_nearest_ones(stored_record: Path) -> None:
    results = get_statistics_batch(
        [str(stored_record)],
        [
            {
                "key": "unknown",
                "statistic": "installed_capacity",
                "parameters": {"bus_carrier": ["ac"]},
            },
        ],
    )

    error = results["unknown"]["error"]
    assert "['ac'] not in the network" in error
    assert "is a bus" not in error
    assert "Nearest bus carriers: 'AC'" in error
