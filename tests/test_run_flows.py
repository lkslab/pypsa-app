"""Tests for the Snakedispatch wrapper flow (``run-workflow-snakedispatch``).

Mirrors ``test_local_runs.py``'s harness: a flow run is registered up front so
its id can be the ``Run.id``, then driven directly through Prefect's flow
engine (``run_flow``) rather than through a live Snakedispatch server. The
only external dependency, ``client_for_backend``, is monkeypatched to hand
back a scripted stub that walks a status sequence, so the whole submit/poll
loop runs in-process and fast.
"""

from __future__ import annotations

import os
import signal
import uuid
from typing import TYPE_CHECKING, Any

import pytest
from prefect.exceptions import TerminationSignal
from sqlalchemy import select

from pypsa_app.backend.models import (
    Project,
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
)
from pypsa_app.backend.services.run_status import TERMINAL_STATUSES
from pypsa_app.backend.tasks import run_flows

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

WORKFLOW_URL = "https://example.invalid/workflow.git"


@pytest.fixture
def app(app_factory):
    """A migrated database plus the admin user; no HTTP router needed."""
    return app_factory()


@pytest.fixture(autouse=True)
def _fast_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never actually sleep between polls."""
    monkeypatch.setattr(run_flows, "_HPC_POLL_INTERVAL", 0.0)


def _project(db: Session, **kwargs: Any) -> Project:
    user = db.scalar(select(User).where(User.username == "system"))
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}", user_id=user.id, **kwargs)
    db.add(project)
    db.commit()
    return project


def _backend(db: Session) -> SnakedispatchBackend:
    backend = SnakedispatchBackend(
        name=f"b-{uuid.uuid4().hex[:6]}",
        url="http://backend.invalid",
        is_active=True,
    )
    db.add(backend)
    db.commit()
    return backend


def _new_flow_run():
    """Register a flow run up front, so its id can be the Run's id."""
    from prefect.client.orchestration import get_client

    with get_client(sync_client=True) as client:
        return client.create_flow_run(run_flows.run_workflow_snakedispatch_flow)


def _queued_run(
    db: Session, project: Project, backend: SnakedispatchBackend, **kwargs: Any
) -> Run:
    flow_run = _new_flow_run()
    user = db.scalar(select(User).where(User.username == "system"))
    run = Run(
        id=flow_run.id,
        user_id=user.id,
        project_id=project.id,
        backend_id=backend.id,
        workflow=kwargs.pop("workflow", WORKFLOW_URL),
        status=RunStatus.QUEUED,
        **kwargs,
    )
    db.add(run)
    db.commit()
    run.flow_run = flow_run
    return run


def _execute(run: Run):
    from prefect.flow_engine import run_flow

    return run_flow(run_flows.run_workflow_snakedispatch_flow, flow_run=run.flow_run)


class _StubClient:
    """Walks a scripted sequence of Snakedispatch job statuses.

    ``submit_job`` returns the first status; each subsequent ``get_job`` call
    advances one step further, holding on the last entry once exhausted.
    """

    def __init__(self, job_id: uuid.UUID, statuses: list[str]) -> None:
        self.job_id = job_id
        self._statuses = statuses
        self.submitted: dict[str, Any] | None = None
        self.get_job_calls = 0
        self.cancelled_job_id: str | None = None

    def submit_job(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.submitted = payload
        return {"job_id": str(self.job_id), "status": self._statuses[0]}

    def get_job(self, job_id: str) -> dict[str, Any]:
        self.get_job_calls += 1
        index = min(self.get_job_calls, len(self._statuses) - 1)
        return {"job_id": job_id, "status": self._statuses[index]}

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        self.cancelled_job_id = job_id
        return {"status": "CANCELLED"}


class _CancellingClient(_StubClient):
    """Delivers a real SIGTERM to this process on the Nth ``get_job`` call.

    A genuine OS signal, not a directly-raised ``TerminationSignal``: Prefect's
    own SIGTERM handler does bookkeeping before raising that a bare ``raise``
    skips, and skipping it hangs the engine's own cancellation dispatch
    (verified by hand — the flow's own ``finally`` runs and completes either
    way, so this only matters for cleanly observing the exception afterwards).
    """

    def __init__(self, job_id: uuid.UUID, cancel_after: int) -> None:
        super().__init__(job_id, statuses=["PENDING"])
        self._cancel_after = cancel_after

    def get_job(self, job_id: str) -> dict[str, Any]:
        self.get_job_calls += 1
        if self.get_job_calls >= self._cancel_after:
            os.kill(os.getpid(), signal.SIGTERM)
        return {"job_id": job_id, "status": "PENDING"}


def _stub(monkeypatch: pytest.MonkeyPatch, client: _StubClient) -> None:
    monkeypatch.setattr(run_flows, "client_for_backend", lambda _backend: client)


def test_walks_pending_running_completed_and_the_row_follows(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(
        db, project, backend, configfile="config/test.yaml", snakemake_args=["-n"]
    )
    job_id = uuid.uuid4()
    client = _StubClient(job_id, ["PENDING", "RUNNING", "COMPLETED"])
    _stub(monkeypatch, client)

    _execute(run)

    assert client.submitted == {
        "workflow": WORKFLOW_URL,
        "workdir_key": str(project.id),
        "configfile": "config/test.yaml",
        "snakemake_args": ["-n"],
    }
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.snakedispatch_job_id == job_id


def test_failed_status_raises_and_marks_the_row(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    client = _StubClient(uuid.uuid4(), ["PENDING", "FAILED"])
    _stub(monkeypatch, client)

    with pytest.raises(run_flows.WorkflowFailedError):
        _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED


def test_error_status_raises_and_marks_the_row_crashed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    client = _StubClient(uuid.uuid4(), ["PENDING", "ERROR"])
    _stub(monkeypatch, client)

    with pytest.raises(run_flows.WorkflowFailedError):
        _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CRASHED


def test_cancellation_cancels_the_job_and_marks_the_row_cancelled(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    job_id = uuid.uuid4()
    client = _CancellingClient(job_id, cancel_after=1)
    _stub(monkeypatch, client)

    # Prefect re-delivers the signal to the previous handler on its way out,
    # which would otherwise kill the test session (see test_local_runs.py).
    previous = signal.signal(signal.SIGTERM, lambda *_: None)
    try:
        with pytest.raises(TerminationSignal):
            _execute(run)
    finally:
        signal.signal(signal.SIGTERM, previous)

    assert client.cancelled_job_id == str(job_id)
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.status in TERMINAL_STATUSES
    assert row.completed_at is not None


def test_completed_at_submit_skips_the_poll_loop(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job Snakedispatch reports terminal on submission never gets polled."""
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    client = _StubClient(uuid.uuid4(), ["COMPLETED"])
    _stub(monkeypatch, client)

    _execute(run)

    assert client.get_job_calls == 0
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
