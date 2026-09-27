"""Submitting flows through the dispatch layer and polling their status.

The state mapping is pinned per Prefect state type against stub flow runs, so
a Prefect rename cannot silently change what the client polls back. One test
drives the real local path end-to-end: `LocalPrefect().start()` serving the
deployments, a network upload through the API, and the status poll to SUCCESS.
"""

import asyncio
import os
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pypsa
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prefect.client.orchestration import get_client
from prefect.client.schemas.objects import StateType
from prefect.settings import (
    PREFECT_LOCAL_STORAGE_PATH,
    PREFECT_SERVER_DATABASE_CONNECTION_URL,
    temporary_settings,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.network_ingest import router as ingest_router
from pypsa_app.backend.api.routes.networks import router as networks_router
from pypsa_app.backend.api.routes.tasks import router as tasks_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import TaskOwner, User
from pypsa_app.backend.settings import settings
from pypsa_app.backend.tasks import dispatch
from pypsa_app.backend.tasks.flows import import_network_from_file_flow
from pypsa_app.backend.tasks.serving import DEPLOYMENT_NAME, LocalPrefect
from tests.helpers.networks import upload
from tests.helpers.users import add_project, admin_user

pytestmark = pytest.mark.prefect


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (ingest_router, "/networks"),
        (networks_router, "/networks"),
        (tasks_router, "/tasks"),
    )


class _StubState:
    def __init__(
        self, state_type: StateType, message: str | None = None, result: Any = None
    ) -> None:
        self.type = state_type
        self.message = message
        self._result = result

    async def aresult(self, raise_on_failure: bool = True) -> Any:  # noqa: FBT001, FBT002
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


class _StubFlowRun:
    def __init__(self, state: _StubState | None) -> None:
        self.state = state


@pytest.mark.parametrize(
    ("state_type", "expected"),
    [
        (StateType.SCHEDULED, "PENDING"),
        (StateType.PENDING, "PENDING"),
        (StateType.PAUSED, "PENDING"),
        (StateType.RUNNING, "PROGRESS"),
        (StateType.COMPLETED, "SUCCESS"),
        (StateType.FAILED, "FAILURE"),
        (StateType.CRASHED, "FAILURE"),
        (StateType.CANCELLING, "REVOKED"),
        (StateType.CANCELLED, "REVOKED"),
    ],
)
async def test_every_prefect_state_maps_to_a_public_state(
    state_type: StateType, expected: str
) -> None:
    flow_run = _StubFlowRun(_StubState(state_type, result={"status": "success"}))

    response = await dispatch.status_from_flow_run("some-id", flow_run)

    assert response.state == expected


async def test_success_carries_the_persisted_result() -> None:
    payload = {"status": "success", "data": {"answer": 42}}
    flow_run = _StubFlowRun(_StubState(StateType.COMPLETED, result=payload))

    response = await dispatch.status_from_flow_run("some-id", flow_run)

    assert response.state == "SUCCESS"
    assert response.result == payload


async def test_unreadable_result_degrades_to_failure_not_500() -> None:
    flow_run = _StubFlowRun(
        _StubState(StateType.COMPLETED, result=ValueError("storage gone"))
    )

    response = await dispatch.status_from_flow_run("some-id", flow_run)

    assert response.state == "FAILURE"
    assert response.error


async def test_failure_reports_the_state_message() -> None:
    flow_run = _StubFlowRun(_StubState(StateType.FAILED, message="it broke"))

    response = await dispatch.status_from_flow_run("some-id", flow_run)

    assert response.state == "FAILURE"
    assert response.error == "it broke"


async def test_cancelled_reports_revoked() -> None:
    flow_run = _StubFlowRun(_StubState(StateType.CANCELLED))

    response = await dispatch.status_from_flow_run("some-id", flow_run)

    assert response.state == "REVOKED"
    assert response.error == "Task was cancelled"


async def test_missing_state_is_pending() -> None:
    response = await dispatch.status_from_flow_run("some-id", _StubFlowRun(None))

    assert response.state == "PENDING"


async def test_unknown_flow_run_id_is_pending(app: FastAPI) -> None:
    """An id Prefect has never seen polls as PENDING, not as an error."""
    response = await dispatch.get_task_status_response(str(uuid.uuid4()))

    assert response.state == "PENDING"


async def test_queue_task_records_ownership_and_prunes_expired_rows(
    app: FastAPI,
) -> None:
    with new_session() as db:
        owner = db.scalar(select(User).where(User.username == "system"))
        stale = TaskOwner(task_id=str(uuid.uuid4()), user_id=owner.id, label="stale")
        stale.created_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(days=2)
        db.add(stale)
        db.commit()
        stale_id = stale.task_id

        queued = await dispatch.queue_task(
            import_network_from_file_flow,
            owner=owner,
            db=db,
            label="Network import: grid.nc",
            tmp_path="/nowhere.nc",
            original_filename="grid.nc",
            user_id=str(owner.id),
            project_id=str(uuid.uuid4()),
        )

        owners = db.scalars(select(TaskOwner)).all()
        assert {o.task_id for o in owners} == {queued.task_id}
        assert stale_id not in {o.task_id for o in owners}
        assert queued.status_url.endswith(f"/tasks/status/{queued.task_id}")
        queued_owner = db.get(TaskOwner, queued.task_id)
        assert queued_owner.label == "Network import: grid.nc"


async def test_queue_task_truncates_an_overlong_label(app: FastAPI) -> None:
    """The label column is String(255); a longer label must not blow up the
    insert (StringDataRightTruncation on Postgres/server mode)."""
    overlong = "x" * 300

    with new_session() as db:
        owner = db.scalar(select(User).where(User.username == "system"))

        queued = await dispatch.queue_task(
            import_network_from_file_flow,
            owner=owner,
            db=db,
            label=overlong,
            tmp_path="/nowhere.nc",
            original_filename="grid.nc",
            user_id=str(owner.id),
            project_id=str(uuid.uuid4()),
        )

        queued_owner = db.get(TaskOwner, queued.task_id)
        assert queued_owner.label == overlong[:255]
        assert len(queued_owner.label) == 255


async def test_queue_task_is_503_while_the_prefect_api_is_unreachable(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Local mode boots its ephemeral API behind the HTTP server, so a task
    submitted in that window must read as retryable, not as a 500."""
    import httpx

    from pypsa_app.backend.errors import TaskBackendUnavailableError

    async def _unreachable(*args: object, **kwargs: object) -> None:
        raise httpx.ConnectError("All connection attempts failed")

    monkeypatch.setattr(dispatch, "arun_deployment", _unreachable)

    with new_session() as db:
        owner = db.scalar(select(User).where(User.username == "system"))
        with pytest.raises(TaskBackendUnavailableError) as excinfo:
            await dispatch.queue_task(
                import_network_from_file_flow,
                owner=owner,
                db=db,
                label="Network import: grid.nc",
                tmp_path="/nowhere.nc",
                original_filename="grid.nc",
                user_id=str(owner.id),
                project_id=str(uuid.uuid4()),
            )

    assert excinfo.value.status_code == 503


def _wait_for_deployment(name: str, timeout: float = 60) -> None:
    """Block until the serve loop has registered ``name`` with the API."""

    async def _exists() -> bool:
        async with get_client() as client:
            try:
                await client.read_deployment_by_name(name)
            except Exception:  # noqa: BLE001
                return False
            return True

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if asyncio.run(_exists()):
            return
        time.sleep(0.5)
    raise AssertionError(f"deployment {name} never registered")


@pytest.mark.prefect_serve
def test_network_import_task_end_to_end_through_the_serve_loop(
    app: FastAPI,
    sample_network: pypsa.Network,
    tmp_path: Path,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The real local path: serve loop, run_deployment, subprocess, status poll."""
    # The flow subprocess resolves settings from the environment, not from the
    # session harness's in-process context. It cannot get PREFECT_API_URL,
    # a server-only app setting local mode rejects, so it boots its own
    # ephemeral server exactly as in production. Pointing that at the
    # harness's database keeps its state visible to this test, and DATA_DIR
    # is the app-settings side of the same handoff.
    monkeypatch.setenv(
        "PREFECT_SERVER_DATABASE_CONNECTION_URL",
        PREFECT_SERVER_DATABASE_CONNECTION_URL.value(),
    )
    monkeypatch.setenv("DATA_DIR", settings.data_dir)

    LocalPrefect().start()
    _wait_for_deployment(f"import-network-from-file-flow/{DEPLOYMENT_NAME}")

    grid = tmp_path / "grid.nc"
    sample_network.export_to_netcdf(grid)
    client = TestClient(app)

    # The flow subprocess persists its result where LocalPrefect.start pointed
    # the environment. The status poll reads in this thread, where the session
    # harness's settings context would win, so align it explicitly.
    storage = os.environ["PREFECT_LOCAL_STORAGE_PATH"]
    project = add_project(db, admin_user(db))
    with temporary_settings(updates={PREFECT_LOCAL_STORAGE_PATH: storage}):
        task_id = upload(client, grid, str(project.id))

        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            status = client.get(f"/tasks/status/{task_id}")
            assert status.status_code == 200, status.text
            body = status.json()
            assert body["state"] in {"PENDING", "PROGRESS", "SUCCESS"}, (
                body["state"],
                body["error"],
            )
            if body["state"] == "SUCCESS":
                assert body["result"]["status"] == "success"
                assert body["result"]["data"]["filename"] == "grid.nc"
                return
            time.sleep(1)
        raise AssertionError("network import task never reached SUCCESS")
