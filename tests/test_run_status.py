"""Unit tests for the status mapping tables in services/runs/status.py.

Two external vocabularies collapse onto the app's six coarse RunStatus members:
the backend's job state (server-mode runs) and Prefect's StateType (the
poller, once local runs go through Prefect). The Prefect table is exhaustive
over its source enum, so a new member either lands in the switch below or
fails loudly here instead of silently defaulting somewhere downstream.
"""

import uuid

import pytest
from prefect.client.schemas.objects import StateType
from sqlalchemy.orm import Session

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project, Run, RunStatus
from pypsa_app.backend.services.runs.status import (
    REASON_NONZERO_EXIT,
    REASON_PROCESS_DIED,
    TERMINAL_STATUSES,
    apply_backend_status,
    coarse_from_prefect_state,
    transition,
)
from runner.models import JobStatusResponse

pytestmark = pytest.mark.prefect


@pytest.fixture
def db(engine_db: Session) -> Session:
    """The migrated session, parametrised over sqlite and postgres."""
    return engine_db


# --- Prefect StateType -> coarse RunStatus ----------------------------------

PREFECT_STATE_CASES = [
    (StateType.SCHEDULED, RunStatus.QUEUED),
    (StateType.PENDING, RunStatus.QUEUED),
    (StateType.PAUSED, RunStatus.QUEUED),
    (StateType.RUNNING, RunStatus.RUNNING),
    (StateType.CANCELLING, RunStatus.RUNNING),
    (StateType.COMPLETED, RunStatus.COMPLETED),
    (StateType.FAILED, RunStatus.FAILED),
    (StateType.CANCELLED, RunStatus.CANCELLED),
    (StateType.CRASHED, RunStatus.CRASHED),
]


@pytest.mark.parametrize(("state_type", "expected"), PREFECT_STATE_CASES)
def test_coarse_from_prefect_state(state_type: StateType, expected: RunStatus) -> None:
    assert coarse_from_prefect_state(state_type) == expected


@pytest.mark.parametrize("state_type", list(StateType))
def test_coarse_from_prefect_state_missing_flow_run_is_always_crashed(
    state_type: StateType,
) -> None:
    """A vanished flow run is CRASHED no matter what stale state it last held."""
    assert coarse_from_prefect_state(state_type, missing=True) == RunStatus.CRASHED


def test_prefect_state_mapping_is_exhaustive() -> None:
    """Every StateType member maps, so a new Prefect state fails loudly."""
    mapped = {case[0] for case in PREFECT_STATE_CASES}
    assert mapped == set(StateType)


# --- TERMINAL_STATUSES -------------------------------------------------------


def test_terminal_statuses_are_exactly_the_coarse_terminal_members() -> None:
    assert TERMINAL_STATUSES == {
        RunStatus.COMPLETED,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
        RunStatus.CRASHED,
    }


def test_terminal_statuses_exclude_the_non_terminal_members() -> None:
    assert RunStatus.QUEUED not in TERMINAL_STATUSES
    assert RunStatus.RUNNING not in TERMINAL_STATUSES


# --- apply_backend_status ---------------------------------------------------

CALLBACK_URL = "https://example.invalid/hook"


def _run(db: Session, status: RunStatus, **kwargs: object) -> Run:
    """A committed Run row (with its project) on the test database."""
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}", workflow_sha="sha1")
    db.add(project)
    db.commit()
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="w",
        status=status,
        **kwargs,
    )
    db.add(run)
    db.commit()
    return run


def _reload(run_id: uuid.UUID) -> Run:
    """The row as another session sees it, committed state only."""
    with new_session() as other:
        row = other.get(Run, run_id)
        assert row is not None
        other.expunge(row)
        return row


def _cancel_elsewhere(run_id: uuid.UUID, reason: str) -> None:
    with new_session() as other:
        row = other.get(Run, run_id)
        assert row is not None
        row.status = RunStatus.CANCELLED
        row.status_reason = reason
        other.commit()


def test_queued_report_writes_nothing(db: Session) -> None:
    run = _run(db, RunStatus.QUEUED)

    pending = apply_backend_status(
        db, run, JobStatusResponse(job_id="x", state="queued")
    )
    db.commit()

    assert pending is None
    row = _reload(run.id)
    assert row.status is RunStatus.QUEUED
    assert row.started_at is None


def test_running_report_moves_queued_and_sets_started_at_once(db: Session) -> None:
    run = _run(db, RunStatus.QUEUED, callback_url=CALLBACK_URL)

    pending = apply_backend_status(
        db, run, JobStatusResponse(job_id="x", state="running")
    )
    db.commit()

    assert pending is None
    row = _reload(run.id)
    assert row.status is RunStatus.RUNNING
    assert row.started_at is not None
    first = row.started_at

    apply_backend_status(db, run, JobStatusResponse(job_id="x", state="running"))
    db.commit()

    assert _reload(run.id).started_at == first


def test_exited_zero_is_completed(db: Session) -> None:
    run = _run(db, RunStatus.RUNNING, concurrency_lease_id=uuid.uuid4())

    apply_backend_status(
        db, run, JobStatusResponse(job_id="x", state="exited", exit_code=0)
    )
    db.commit()

    row = _reload(run.id)
    assert row.status is RunStatus.COMPLETED
    assert row.exit_code == 0
    assert row.status_reason is None
    assert row.completed_at is not None
    assert row.concurrency_lease_id is None


def test_exited_nonzero_is_failed_with_reason(db: Session) -> None:
    run = _run(db, RunStatus.RUNNING)

    apply_backend_status(
        db, run, JobStatusResponse(job_id="x", state="exited", exit_code=2)
    )
    db.commit()

    row = _reload(run.id)
    assert row.status is RunStatus.FAILED
    assert row.exit_code == 2
    assert row.status_reason == REASON_NONZERO_EXIT.format(code=2)


def test_exited_without_code_is_failed_process_died(db: Session) -> None:
    run = _run(db, RunStatus.RUNNING)

    apply_backend_status(
        db, run, JobStatusResponse(job_id="x", state="exited", exit_code=None)
    )
    db.commit()

    row = _reload(run.id)
    assert row.status is RunStatus.FAILED
    assert row.exit_code is None
    assert row.status_reason == REASON_PROCESS_DIED


def test_exited_from_queued_backfills_started_at(db: Session) -> None:
    run = _run(db, RunStatus.QUEUED)

    apply_backend_status(
        db, run, JobStatusResponse(job_id="x", state="exited", exit_code=0)
    )
    db.commit()

    row = _reload(run.id)
    assert row.started_at is not None
    assert row.completed_at is not None


def test_direct_terminal_transition_leaves_started_at_null(db: Session) -> None:
    run = _run(db, RunStatus.QUEUED)

    won = transition(db, run.id, RunStatus.CANCELLED)
    db.commit()

    assert won is not None
    row = _reload(run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.started_at is None


def test_only_from_narrows_the_terminal_guard(db: Session) -> None:
    run = _run(db, RunStatus.RUNNING)

    lost = transition(db, run.id, RunStatus.FAILED, only_from=RunStatus.QUEUED)
    db.commit()

    assert lost is None
    assert _reload(run.id).status is RunStatus.RUNNING

    won = transition(db, run.id, RunStatus.FAILED, only_from=RunStatus.RUNNING)
    db.commit()

    assert won is not None
    assert _reload(run.id).status is RunStatus.FAILED


def test_terminal_row_never_regresses_to_non_terminal(db: Session) -> None:
    """A stale report arriving after the row settled must not resurrect it."""
    run = _run(db, RunStatus.CRASHED)

    pending = apply_backend_status(
        db, run, JobStatusResponse(job_id="x", state="running")
    )
    db.commit()

    assert pending is None
    assert _reload(run.id).status is RunStatus.CRASHED


def test_running_never_regresses_to_queued(db: Session) -> None:
    run = _run(db, RunStatus.RUNNING)

    pending = apply_backend_status(
        db, run, JobStatusResponse(job_id="x", state="queued")
    )
    db.commit()

    assert pending is None
    assert _reload(run.id).status is RunStatus.RUNNING


def test_running_report_loses_to_a_concurrent_cancel(db: Session) -> None:
    run = _run(db, RunStatus.QUEUED, callback_url=CALLBACK_URL)
    _cancel_elsewhere(run.id, "cancelled by user")

    pending = apply_backend_status(
        db, run, JobStatusResponse(job_id="x", state="running")
    )
    db.commit()

    assert pending is None
    row = _reload(run.id)
    assert row.status is RunStatus.CANCELLED
    assert run.status is RunStatus.CANCELLED


def test_exited_report_loses_to_a_concurrent_cancel(db: Session) -> None:
    """A cancelled job dying under SIGTERM reports ``exited`` with no code.
    That must not flip the settled CANCELLED outcome to FAILED."""
    run = _run(db, RunStatus.QUEUED, callback_url=CALLBACK_URL)
    _cancel_elsewhere(run.id, "cancelled by user")

    pending = apply_backend_status(
        db, run, JobStatusResponse(job_id="x", state="exited", exit_code=None)
    )
    db.commit()

    assert pending is None
    row = _reload(run.id)
    assert row.status is RunStatus.CANCELLED
    assert row.status_reason == "cancelled by user"
    assert run.status is RunStatus.CANCELLED
    assert run.status_reason == "cancelled by user"


def test_terminal_callback_carries_written_status_and_fires_once(db: Session) -> None:
    run = _run(db, RunStatus.RUNNING, callback_url=CALLBACK_URL)
    report = JobStatusResponse(job_id="x", state="exited", exit_code=0)

    first = apply_backend_status(db, run, report)
    db.commit()
    second = apply_backend_status(db, run, report)
    db.commit()

    assert first is not None
    assert first.url == CALLBACK_URL
    assert first.payload == {"run_id": str(run.id), "status": RunStatus.COMPLETED.value}
    assert second is None


def test_terminal_without_callback_url_returns_none(db: Session) -> None:
    run = _run(db, RunStatus.RUNNING)

    pending = apply_backend_status(
        db, run, JobStatusResponse(job_id="x", state="exited", exit_code=0)
    )

    assert pending is None


def test_git_sha_and_dirty_are_copied(db: Session) -> None:
    run = _run(db, RunStatus.RUNNING)

    apply_backend_status(
        db,
        run,
        JobStatusResponse(
            job_id="x", state="running", git_sha="abc123", git_dirty=True
        ),
    )
    db.commit()

    row = _reload(run.id)
    assert row.git_sha == "abc123"
    assert row.git_dirty is True


def test_never_moves_the_project_pin(db: Session) -> None:
    run = _run(db, RunStatus.RUNNING)

    apply_backend_status(
        db, run, JobStatusResponse(job_id="x", state="running", git_sha="sha2")
    )
    db.commit()

    assert _reload(run.id).git_sha == "sha2"
    with new_session() as other:
        project = other.get(Project, run.project_id)
        assert project is not None
        assert project.workflow_sha == "sha1"
