"""The batch statistics endpoint and its per-spec failure isolation.

A report mounts a dozen blocks at once, so the batch is what keeps that one task.
The thing worth guarding is that a spec the network cannot answer comes back as
an error under its own key instead of losing the other eleven results.
"""

from pathlib import Path

import pytest

from pypsa_app.backend.services.networks.statistics import get_statistics_batch
from pypsa_app.backend.settings import settings

pytestmark = pytest.mark.prefect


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
