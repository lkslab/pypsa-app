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

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Project,
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
    utcnow,
)
from pypsa_app.backend.services import run_status
from pypsa_app.backend.services.run_status import (
    REASON_BACKEND_UNREACHABLE,
    REASON_JOB_UNKNOWN,
    REASON_SUBMIT_FAILED,
    REASON_TIMED_OUT,
    TERMINAL_STATUSES,
)
from pypsa_app.backend.services.snakedispatch import SnakedispatchError
from pypsa_app.backend.tasks import run_hpc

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
    monkeypatch.setattr(run_hpc, "_HPC_POLL_INTERVAL", 0.0)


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
        return client.create_flow_run(run_hpc.run_workflow_snakedispatch_flow)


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

    return run_flow(run_hpc.run_workflow_snakedispatch_flow, flow_run=run.flow_run)


class _StubClient:
    """Walks a scripted sequence of Snakedispatch job responses.

    ``submit_job`` returns the first entry; each subsequent ``get_job`` call
    advances one step further, holding on the last entry once exhausted. Each
    entry is a bare status string, a full job dict (for tests that also
    assert synced snapshot fields), or an ``Exception`` instance to raise
    from ``get_job`` for that call instead of returning anything (never used
    as the first/submit entry).
    """

    def __init__(self, job_id: uuid.UUID, statuses: list[Any]) -> None:
        self.job_id = job_id
        self._statuses = statuses
        self.submitted: dict[str, Any] | None = None
        self.get_job_calls = 0
        self.cancelled_job_id: str | None = None

    @staticmethod
    def _as_job(job_id: str, entry: Any) -> dict[str, Any]:
        body = entry if isinstance(entry, dict) else {"status": entry}
        return {"job_id": job_id, **body}

    def submit_job(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.submitted = payload
        return self._as_job(str(self.job_id), self._statuses[0])

    def get_job(self, job_id: str) -> dict[str, Any]:
        self.get_job_calls += 1
        index = min(self.get_job_calls, len(self._statuses) - 1)
        entry = self._statuses[index]
        if isinstance(entry, Exception):
            raise entry
        return self._as_job(job_id, entry)

    def cancel_job(self, job_id: str) -> dict[str, Any]:
        self.cancelled_job_id = job_id
        return {"status": "CANCELLED"}


class _SubmitFailingClient:
    """Fails at submission itself, before any remote job exists."""

    def __init__(self, error: Exception) -> None:
        self._error = error
        self.get_job_calls = 0
        self.cancelled_job_id: str | None = None

    def submit_job(self, payload: dict[str, Any]) -> dict[str, Any]:
        raise self._error

    def get_job(self, job_id: str) -> dict[str, Any]:
        self.get_job_calls += 1
        raise AssertionError("get_job must never be called: submission never succeeded")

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


class _ForcedTimeoutThenCancellingClient(_CancellingClient):
    """Simulates the reconcile loop's duration cap winning the race.

    Right before delivering the SIGTERM that stands in for Prefect's own
    cancellation, this forces the row FAILED/``REASON_TIMED_OUT`` directly —
    exactly what ``run_reconcile._reconcile_row`` writes before asking
    Prefect to cancel the flow run. The flow's own ``finally``
    (``_finalize_non_terminal_row``) must see the row already terminal and
    leave it alone, while still best-effort cancelling the remote job.
    """

    def __init__(self, job_id: uuid.UUID, run_id: uuid.UUID, cancel_after: int) -> None:
        super().__init__(job_id, cancel_after)
        self._run_id = run_id

    def get_job(self, job_id: str) -> dict[str, Any]:
        self.get_job_calls += 1
        if self.get_job_calls >= self._cancel_after:
            with new_session() as db:
                run = db.get(Run, self._run_id)
                run.status = RunStatus.FAILED
                run.status_reason = REASON_TIMED_OUT
                run.completed_at = utcnow()
                db.commit()
            os.kill(os.getpid(), signal.SIGTERM)
        return {"job_id": job_id, "status": "PENDING"}


def _stub(monkeypatch: pytest.MonkeyPatch, client: _StubClient) -> None:
    monkeypatch.setattr(run_hpc, "client_for_backend", lambda _backend: client)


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

    with pytest.raises(run_hpc.WorkflowFailedError):
        _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason is None


def test_error_status_raises_and_marks_the_row_crashed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    client = _StubClient(uuid.uuid4(), ["PENDING", "ERROR"])
    _stub(monkeypatch, client)

    with pytest.raises(run_hpc.WorkflowFailedError):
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


def test_row_force_failed_before_finally_is_left_untouched_but_still_cancelled(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reconcile loop's duration cap forcing the row FAILED an instant
    before Prefect's own cancellation reaches this flow is the same race as
    ``cancel_run`` winning it (see the route-cancel test above): the flow's
    ``finally`` must see the row already terminal, with its reason, and must
    not overwrite either — while still best-effort cancelling the remote job,
    since only the reconcile loop's separate Prefect call handles the flow
    run itself.
    """
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    job_id = uuid.uuid4()
    client = _ForcedTimeoutThenCancellingClient(job_id, run.id, cancel_after=1)
    _stub(monkeypatch, client)

    previous = signal.signal(signal.SIGTERM, lambda *_: None)
    try:
        with pytest.raises(TerminationSignal):
            _execute(run)
    finally:
        signal.signal(signal.SIGTERM, previous)

    assert client.cancelled_job_id == str(job_id)
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_TIMED_OUT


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


def test_happy_path_carries_snapshot_fields_onto_the_row(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    job_id = uuid.uuid4()
    client = _StubClient(
        job_id,
        [
            "PENDING",
            {
                "status": "RUNNING",
                "started_at": "2024-01-02T03:04:05",
                "git_sha": "abc123",
            },
            {
                "status": "COMPLETED",
                "completed_at": "2024-01-02T04:00:00",
                "exit_code": 0,
                "total_job_count": 9,
                "jobs_finished": 9,
            },
        ],
    )
    _stub(monkeypatch, client)

    _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.started_at is not None
    assert row.completed_at is not None
    assert row.git_sha == "abc123"
    assert row.exit_code == 0
    assert (row.total_job_count, row.jobs_finished) == (9, 9)
    # The earliest run to report a git_sha pins the project's ground truth.
    assert db.get(Project, project.id).workflow_sha == "abc123"


def test_submit_time_exception_marks_the_row_failed_not_queued(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    client = _SubmitFailingClient(SnakedispatchError(503, "backend unreachable"))
    _stub(monkeypatch, client)

    with pytest.raises(SnakedispatchError):
        _execute(run)

    assert client.get_job_calls == 0
    assert client.cancelled_job_id is None
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.snakedispatch_job_id is None
    assert row.status_reason == REASON_SUBMIT_FAILED


def test_transient_poll_error_retries_without_cancelling(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A mid-poll network blip is retried, never read as the job being gone."""
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    job_id = uuid.uuid4()
    client = _StubClient(
        job_id,
        [
            "PENDING",
            SnakedispatchError(503, "backend restarting"),
            "RUNNING",
            "COMPLETED",
        ],
    )
    _stub(monkeypatch, client)

    _execute(run)

    assert client.cancelled_job_id is None
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED


def test_job_not_found_mid_poll_marks_row_crashed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A 404 means the job is genuinely gone: CRASHED, not CANCELLED."""
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    job_id = uuid.uuid4()
    client = _StubClient(job_id, ["PENDING", SnakedispatchError(404, "gone")])
    _stub(monkeypatch, client)

    with pytest.raises(run_hpc.WorkflowFailedError):
        _execute(run)

    assert client.cancelled_job_id is None
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CRASHED
    assert row.status_reason == REASON_JOB_UNKNOWN


def test_consecutive_transient_errors_past_the_threshold_mark_row_crashed(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A backend that never recovers is eventually given up on, not polled forever."""
    monkeypatch.setattr(run_hpc, "_MAX_CONSECUTIVE_POLL_ERRORS", 3)
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    job_id = uuid.uuid4()
    client = _StubClient(
        job_id,
        ["PENDING", *([SnakedispatchError(503, "still down")] * 10)],
    )
    _stub(monkeypatch, client)

    with pytest.raises(run_hpc.WorkflowFailedError):
        _execute(run)

    assert client.cancelled_job_id is None
    assert client.get_job_calls == 3
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CRASHED
    assert row.status_reason == REASON_BACKEND_UNREACHABLE


# --- run callbacks ----------------------------------------------------------


def test_fresh_terminal_fires_the_run_callback_once(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wrapper flow itself settles a flow-wrapped HPC run, so it must be
    the one to fire the callback on a fresh terminal transition."""
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend, callback_url="http://listener.invalid/hook")
    job_id = uuid.uuid4()
    client = _StubClient(job_id, ["PENDING", "COMPLETED"])
    _stub(monkeypatch, client)
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(
        run_hpc,
        "send_pending",
        lambda p: calls.append((p.payload["run_id"], p.payload["status"])),
    )

    _execute(run)

    assert calls == [(str(run.id), RunStatus.COMPLETED.value)]


def test_cancelled_via_route_does_not_double_fire_from_the_flow(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Simulates cancel_run's route having already settled and notified for
    this row — the common race between a route-initiated cancellation and
    this flow's own ``finally``. The fresh read there must see the row already
    terminal and fire nothing more.
    """
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend, callback_url="http://listener.invalid/hook")
    run.status = RunStatus.CANCELLED
    run.status_reason = "already settled"
    db.commit()
    client = _SubmitFailingClient(SnakedispatchError(503, "backend unreachable"))
    _stub(monkeypatch, client)
    calls: list[str] = []
    monkeypatch.setattr(
        run_hpc, "send_pending", lambda p: calls.append(p.payload["run_id"])
    )

    with pytest.raises(SnakedispatchError):
        _execute(run)

    assert calls == []
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.status_reason == "already settled"


# --- heartbeat ----------------------------------------------------------
#
# Prefect 3 runners heartbeat nothing back by default, so a SIGKILLed worker
# leaves its flow run RUNNING forever as far as Prefect is concerned. The
# reconcile poller's only way to catch that is this app-level heartbeat,
# which the poll loop must bump on every tick it reaches.


def test_poll_job_bumps_heartbeat_across_successive_polls(db: Session) -> None:
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    run.status = RunStatus.RUNNING
    db.commit()
    spec = run_hpc._hpc_spec_from(run)
    job_id = uuid.uuid4()
    client = _StubClient(job_id, ["RUNNING", "RUNNING", "RUNNING"])

    run_hpc._poll_job(spec, client, job_id)
    db.expire_all()
    first = db.get(Run, run.id).heartbeat_at
    assert first is not None

    run_hpc._poll_job(spec, client, job_id)
    db.expire_all()
    second = db.get(Run, run.id).heartbeat_at

    assert second > first


def test_poll_job_bumps_heartbeat_even_on_a_transient_error(db: Session) -> None:
    """A tick that changes nothing else on the row (a polling blip) still
    commits the heartbeat: the worker itself is still alive and ticking."""
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    run.status = RunStatus.RUNNING
    db.commit()
    spec = run_hpc._hpc_spec_from(run)
    job_id = uuid.uuid4()
    client = _StubClient(job_id, ["PENDING", SnakedispatchError(503, "down")])

    polled = run_hpc._poll_job(spec, client, job_id)

    assert polled is None
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.heartbeat_at is not None
    assert row.status is RunStatus.RUNNING


def test_bump_heartbeat_never_raises_on_a_db_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bump is a liveness signal, not part of the run's own result: a
    failure bumping it must never take the run down with it."""

    def _boom() -> None:
        msg = "db unreachable"
        raise RuntimeError(msg)

    monkeypatch.setattr(run_status, "new_session", _boom)

    run_status.bump_heartbeat(uuid.uuid4())  # must not raise
