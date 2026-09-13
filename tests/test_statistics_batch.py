"""The batch statistics endpoint and its per-spec failure isolation.

A report mounts a dozen blocks at once, so the batch is what keeps that one task.
The thing worth guarding is that a spec the network cannot answer comes back as
an error under its own key instead of losing the other eleven results.
"""

import uuid
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from pypsa_app.backend.api.routes.statistics import router as statistics_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Network, Project, User
from pypsa_app.backend.schemas.statistics import MAX_BATCH_SPECS
from pypsa_app.backend.services.statistics import get_statistics_batch
from pypsa_app.backend.settings import settings

pytestmark = pytest.mark.prefect


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((statistics_router, "/statistics"))


@pytest.fixture
def stored_record(app: FastAPI, make_record) -> Path:
    """The sample network as a record under the dir paths are validated against."""
    return make_record(settings.networks_path / "sample")


@pytest.fixture
def network(stored_record: Path) -> Network:
    with new_session() as db:
        owner = db.scalar(select(User).where(User.username == "system"))
        project = Project(user_id=owner.id, name="p")
        db.add(project)
        db.flush()
        network = Network(
            user_id=owner.id,
            project_id=project.id,
            filename="sample.nc",
            record_path=str(stored_record),
        )
        db.add(network)
        db.commit()
        db.refresh(network)
        return network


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


def test_more_specs_than_the_cap_is_rejected(app: FastAPI, network: Network) -> None:
    body = {
        "network_ids": [str(network.id)],
        "specs": [
            {"key": f"k{i}", "statistic": "capex"} for i in range(MAX_BATCH_SPECS + 1)
        ],
    }

    res = TestClient(app).post("/statistics/batch", json=body)

    assert res.status_code == 422


def test_an_empty_spec_list_is_rejected(app: FastAPI, network: Network) -> None:
    res = TestClient(app).post(
        "/statistics/batch", json={"network_ids": [str(network.id)], "specs": []}
    )

    assert res.status_code == 422


def test_an_unknown_statistic_is_rejected_at_the_boundary(
    app: FastAPI, network: Network
) -> None:
    res = TestClient(app).post(
        "/statistics/batch",
        json={
            "network_ids": [str(network.id)],
            "specs": [{"key": "k", "statistic": "system"}],
        },
    )

    assert res.status_code == 422


def test_an_unknown_network_is_404(app: FastAPI, network: Network) -> None:
    res = TestClient(app).post(
        "/statistics/batch",
        json={
            "network_ids": [str(uuid.uuid4())],
            "specs": [{"key": "k", "statistic": "capex"}],
        },
    )

    assert res.status_code == 404


def test_a_queued_batch_comes_back_with_a_task_to_poll(
    app: FastAPI, network: Network
) -> None:
    res = TestClient(app).post(
        "/statistics/batch",
        json={
            "network_ids": [str(network.id)],
            "specs": [{"key": "k", "statistic": "installed_capacity"}],
        },
    )

    assert res.status_code == 200, res.text
    assert res.json()["status_url"].endswith(res.json()["task_id"])
