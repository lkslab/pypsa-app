"""Tests for the Snakedispatch wrapper flow (``run-workflow-snakedispatch``).

Mirrors ``test_local_runs.py``'s harness: a flow run is registered up front so
its id can be the ``Run.id``, then driven directly through Prefect's flow
engine (``run_flow``) rather than through a live Snakedispatch server. The
only external dependency, ``compute_backend_for``, is monkeypatched to hand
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
from pypsa_app.backend.services.compute import ComputeError
from pypsa_app.backend.services.project_workdir import project_dir
from pypsa_app.backend.services.run_status import (
    REASON_BACKEND_UNREACHABLE,
    REASON_JOB_UNKNOWN,
    REASON_SUBMIT_FAILED,
    REASON_TIMED_OUT,
    TERMINAL_STATUSES,
)
from pypsa_app.backend.tasks import run_hpc
from snakedispatch.models import JobCreate, JobStatusResponse, TailResponse
from tests.helpers.flows import new_flow_run

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.prefect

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


def _queued_run(
    db: Session, project: Project, backend: SnakedispatchBackend, **kwargs: Any
) -> Run:
    flow_run = new_flow_run(run_hpc.run_workflow_snakedispatch_flow)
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
    """Walks a scripted sequence of launcher job-status responses.

    ``create`` returns the first entry. Each subsequent ``status`` call
    advances one step further, holding on the last entry once exhausted. Each
    entry is a bare state string (``"queued"``/``"running"``), a full status
    dict (for tests that also assert synced fields like ``git_sha`` or
    ``exit_code``), or an ``Exception`` instance to raise from ``status`` for
    that call instead of returning anything (never used as the first/submit
    entry).
    """

    def __init__(self, statuses: list[Any], events: list[Any] | None = None) -> None:
        self._statuses = statuses
        # Walked the same way as ``statuses`` (indexed by ``get_job_calls``).
        # Each entry is the raw ``events.jsonl`` text a tail call for that
        # tick returns, or an ``Exception`` to raise from ``tail`` instead.
        # None (the default) means every tail call returns no new data.
        self._events = events
        self.submitted: dict[str, Any] | None = None
        self.get_job_calls = 0
        self.cancelled_job_id: str | None = None
        # Every offset a tail("events", ...) call was made with, in order,
        # lets a test assert the offset actually carries forward.
        self.tail_offsets: list[int] = []

    @staticmethod
    def _as_status(job_id: str, entry: Any) -> JobStatusResponse:
        body = entry if isinstance(entry, dict) else {"state": entry}
        defaults = {"exit_code": None, "git_sha": None}
        return JobStatusResponse(job_id=job_id, **{**defaults, **body})

    def create(self, job_id: str, spec: JobCreate) -> JobStatusResponse:
        self.submitted = spec.model_dump(exclude_none=True)
        return self._as_status(job_id, self._statuses[0])

    def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        self.get_job_calls += 1
        index = min(self.get_job_calls, len(self._statuses) - 1)
        entry = self._statuses[index]
        if isinstance(entry, Exception):
            raise entry
        return self._as_status(job_id, entry)

    def tail(
        self, job_id: str, workdir: str, stream: str, offset: int, limit: int = 65536
    ) -> TailResponse:
        assert stream == "events"
        self.tail_offsets.append(offset)
        if self._events is None:
            return TailResponse(
                stream=stream, offset=offset, next_offset=offset, data="", exited=False
            )
        index = min(self.get_job_calls, len(self._events) - 1)
        entry = self._events[index]
        if isinstance(entry, Exception):
            raise entry
        return TailResponse(
            stream=stream,
            offset=offset,
            next_offset=offset + len(entry),
            data=entry,
            exited=False,
        )

    def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        self.cancelled_job_id = job_id
        return JobStatusResponse(job_id=job_id, state="exited", exit_code=None)


class _SubmitFailingClient:
    """Fails at submission itself, before any remote job exists."""

    def __init__(self, error: Exception) -> None:
        self._error = error
        self.get_job_calls = 0
        self.cancelled_job_id: str | None = None

    def create(self, job_id: str, spec: JobCreate) -> JobStatusResponse:
        raise self._error

    def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        self.get_job_calls += 1
        raise AssertionError("status must never be called: submission never succeeded")

    def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        self.cancelled_job_id = job_id
        return JobStatusResponse(job_id=job_id, state="exited", exit_code=None)


class _CancellingClient(_StubClient):
    """Delivers a real SIGTERM to this process on the Nth ``status`` call.

    A genuine OS signal, not a directly-raised ``TerminationSignal``: Prefect's
    own SIGTERM handler does bookkeeping before raising that a bare ``raise``
    skips, and skipping it hangs the engine's own cancellation dispatch
    (verified by hand — the flow's own ``finally`` runs and completes either
    way, so this only matters for cleanly observing the exception afterwards).
    """

    def __init__(self, cancel_after: int) -> None:
        super().__init__(statuses=["queued"])
        self._cancel_after = cancel_after

    def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        self.get_job_calls += 1
        if self.get_job_calls >= self._cancel_after:
            os.kill(os.getpid(), signal.SIGTERM)
        return self._as_status(job_id, "queued")


class _ForcedTimeoutThenCancellingClient(_CancellingClient):
    """Simulates the reconcile loop's duration cap winning the race.

    Right before delivering the SIGTERM that stands in for Prefect's own
    cancellation, this forces the row FAILED/``REASON_TIMED_OUT`` directly,
    exactly what ``run_reconcile._reconcile_row`` writes before asking
    Prefect to cancel the flow run. The flow's own ``finally``
    (``_finalize_non_terminal_row``) must see the row already terminal and
    leave it alone, while still best-effort cancelling the remote job.
    """

    def __init__(self, run_id: uuid.UUID, cancel_after: int) -> None:
        super().__init__(cancel_after)
        self._run_id = run_id

    def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        self.get_job_calls += 1
        if self.get_job_calls >= self._cancel_after:
            with new_session() as db:
                run = db.get(Run, self._run_id)
                run.status = RunStatus.FAILED
                run.status_reason = REASON_TIMED_OUT
                run.completed_at = utcnow()
                db.commit()
            os.kill(os.getpid(), signal.SIGTERM)
        return self._as_status(job_id, "queued")


def _stub(monkeypatch: pytest.MonkeyPatch, client: _StubClient) -> None:
    monkeypatch.setattr(run_hpc, "compute_backend_for", lambda _backend: client)


def test_walks_pending_running_completed_and_the_row_follows(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(
        db, project, backend, configfile="config/test.yaml", snakemake_args=["-n"]
    )
    client = _StubClient(["queued", "running", {"state": "exited", "exit_code": 0}])
    _stub(monkeypatch, client)

    _execute(run)

    assert client.submitted == {
        "workdir_path": str(project_dir(project)),
        "configfile": "config/test.yaml",
        "snakemake_args": ["-n"],
    }
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.snakedispatch_job_id == run.id


def test_failed_status_raises_and_marks_the_row(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    client = _StubClient(["queued", {"state": "exited", "exit_code": 1}])
    _stub(monkeypatch, client)

    with pytest.raises(run_hpc.WorkflowFailedError):
        _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == "snakemake exited with code 1"


def test_cancellation_cancels_the_job_and_marks_the_row_cancelled(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    client = _CancellingClient(cancel_after=1)
    _stub(monkeypatch, client)

    # Prefect re-delivers the signal to the previous handler on its way out,
    # which would otherwise kill the test session (see test_local_runs.py).
    previous = signal.signal(signal.SIGTERM, lambda *_: None)
    try:
        with pytest.raises(TerminationSignal):
            _execute(run)
    finally:
        signal.signal(signal.SIGTERM, previous)

    assert client.cancelled_job_id == str(run.id)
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
    ``cancel_run`` winning it (see the route-cancel test above). The flow's
    ``finally`` must see the row already terminal, with its reason, and must
    not overwrite either, while still best-effort cancelling the remote job
    since only the reconcile loop's separate Prefect call handles the flow
    run itself.
    """
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    client = _ForcedTimeoutThenCancellingClient(run.id, cancel_after=1)
    _stub(monkeypatch, client)

    previous = signal.signal(signal.SIGTERM, lambda *_: None)
    try:
        with pytest.raises(TerminationSignal):
            _execute(run)
    finally:
        signal.signal(signal.SIGTERM, previous)

    assert client.cancelled_job_id == str(run.id)
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.FAILED
    assert row.status_reason == REASON_TIMED_OUT


def test_completed_at_submit_skips_the_poll_loop(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job the launcher reports terminal on submission never gets polled."""
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    client = _StubClient([{"state": "exited", "exit_code": 0}])
    _stub(monkeypatch, client)

    _execute(run)

    assert client.get_job_calls == 0
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED


def test_terminal_at_submit_still_tails_progress_once(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A job the launcher reports terminal on submission never gets polled
    (test_completed_at_submit_skips_the_poll_loop above), so the poll loop's
    own tail-and-fold never runs either. The submit path must tail the
    events stream once itself so total_job_count/jobs_finished still land."""
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    event = '{"event": "progress", "done": 4, "total": 4}\n'
    client = _StubClient([{"state": "exited", "exit_code": 0}], events=[event])
    _stub(monkeypatch, client)

    _execute(run)

    assert client.get_job_calls == 0
    assert client.tail_offsets == [0]
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.jobs_finished == 4
    assert row.total_job_count == 4


def test_happy_path_carries_snapshot_fields_onto_the_row(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    client = _StubClient(
        [
            "queued",
            {"state": "running", "git_sha": "abc123"},
            {"state": "exited", "exit_code": 0},
        ]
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
    # The earliest run to report a git_sha pins the project's ground truth.
    assert db.get(Project, project.id).workflow_sha == "abc123"


def test_submit_time_exception_marks_the_row_failed_not_queued(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    client = _SubmitFailingClient(ComputeError(503, "backend unreachable"))
    _stub(monkeypatch, client)

    with pytest.raises(ComputeError):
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
    client = _StubClient(
        [
            "queued",
            ComputeError(503, "backend restarting"),
            "running",
            {"state": "exited", "exit_code": 0},
        ]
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
    client = _StubClient(["queued", ComputeError(404, "gone")])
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
    client = _StubClient(["queued", *([ComputeError(503, "still down")] * 10)])
    _stub(monkeypatch, client)

    with pytest.raises(run_hpc.WorkflowFailedError):
        _execute(run)

    assert client.cancelled_job_id is None
    assert client.get_job_calls == 3
    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.CRASHED
    assert row.status_reason == REASON_BACKEND_UNREACHABLE


def test_progress_events_on_the_tail_land_on_the_row_and_the_offset_advances(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each tick tails from where the last one left off, never from 0, and
    the latest progress event on that tail lands on the row's job counts."""
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    event_1 = '{"event": "progress", "done": 1, "total": 4}\n'
    event_2 = '{"event": "progress", "done": 3, "total": 4}\n'
    client = _StubClient(
        ["queued", "running", "running", {"state": "exited", "exit_code": 0}],
        events=["", event_1, event_2, ""],
    )
    _stub(monkeypatch, client)

    _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    # The last progress event seen (tick 2's), not tick 3's empty tail.
    assert row.jobs_finished == 3
    assert row.total_job_count == 4
    assert client.tail_offsets == [0, len(event_1), len(event_1) + len(event_2)]


def test_tail_failure_is_logged_and_skipped_not_fatal(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A tail error must never fail the tick or the job status it already
    obtained from ``get_job``."""
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend)
    client = _StubClient(
        ["queued", "running", {"state": "exited", "exit_code": 0}],
        events=["", ComputeError(503, "tail backend down"), ""],
    )
    _stub(monkeypatch, client)

    _execute(run)

    db.expire_all()
    row = db.get(Run, run.id)
    assert row.status is RunStatus.COMPLETED
    # The offset never advances past a failed tail.
    assert client.tail_offsets == [0, 0]


# --- run callbacks ----------------------------------------------------------


def test_fresh_terminal_fires_the_run_callback_once(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The wrapper flow itself settles a flow-wrapped HPC run, so it must be
    the one to fire the callback on a fresh terminal transition."""
    project = _project(db)
    backend = _backend(db)
    run = _queued_run(db, project, backend, callback_url="http://listener.invalid/hook")
    client = _StubClient(["queued", {"state": "exited", "exit_code": 0}])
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
    client = _SubmitFailingClient(ComputeError(503, "backend unreachable"))
    _stub(monkeypatch, client)
    calls: list[str] = []
    monkeypatch.setattr(
        run_hpc, "send_pending", lambda p: calls.append(p.payload["run_id"])
    )

    with pytest.raises(ComputeError):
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
    client = _StubClient(["running", "running", "running"])

    run_hpc._poll_job(spec, client, job_id, 0)
    db.expire_all()
    first = db.get(Run, run.id).heartbeat_at
    assert first is not None

    run_hpc._poll_job(spec, client, job_id, 0)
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
    client = _StubClient(["queued", ComputeError(503, "down")])

    polled, _next_offset = run_hpc._poll_job(spec, client, job_id, 0)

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
