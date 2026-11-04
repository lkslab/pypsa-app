"""Unit tests for the run status writes in services/runs/status.py.

``transition`` is the one guarded writer of a run row and closes the run's open job on a
terminal write. ``apply_backend_status`` folds the backend's job state onto the row
without writing a terminal.
"""

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend import jobs
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Job, Project, Run, RunStatus
from pypsa_app.backend.services.runs.status import (
    TERMINAL_STATUSES,
    apply_backend_status,
    transition,
)
from runner.models import JobStatusResponse
from tests.helpers.study import study_of


@pytest.fixture
def db(engine_db: Session) -> Session:
    """The migrated session, parametrised over sqlite and postgres."""
    return engine_db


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


def _study_linked_run(db: Session, status: RunStatus) -> Run:
    """A committed Run linked to a study."""
    run = _run(db, status)
    run.study_id = study_of(db, run.project).id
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

    apply_backend_status(db, run, JobStatusResponse(job_id="x", state="queued"))
    db.commit()

    row = _reload(run.id)
    assert row.status is RunStatus.QUEUED
    assert row.started_at is None


def test_running_report_moves_queued_and_sets_started_at_once(db: Session) -> None:
    run = _run(db, RunStatus.QUEUED, callback_url=CALLBACK_URL)

    apply_backend_status(db, run, JobStatusResponse(job_id="x", state="running"))
    db.commit()

    row = _reload(run.id)
    assert row.status is RunStatus.RUNNING
    assert row.started_at is not None
    first = row.started_at

    apply_backend_status(db, run, JobStatusResponse(job_id="x", state="running"))
    db.commit()

    assert _reload(run.id).started_at == first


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

    apply_backend_status(db, run, JobStatusResponse(job_id="x", state="running"))
    db.commit()

    assert _reload(run.id).status is RunStatus.CRASHED


def test_running_never_regresses_to_queued(db: Session) -> None:
    run = _run(db, RunStatus.RUNNING)

    apply_backend_status(db, run, JobStatusResponse(job_id="x", state="queued"))
    db.commit()

    assert _reload(run.id).status is RunStatus.RUNNING


def test_running_report_loses_to_a_concurrent_cancel(db: Session) -> None:
    run = _run(db, RunStatus.QUEUED, callback_url=CALLBACK_URL)
    _cancel_elsewhere(run.id, "cancelled by user")

    apply_backend_status(db, run, JobStatusResponse(job_id="x", state="running"))
    db.commit()

    row = _reload(run.id)
    assert row.status is RunStatus.CANCELLED
    assert run.status is RunStatus.CANCELLED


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


def test_exited_report_on_a_queued_row_moves_it_to_running_not_terminal(
    db: Session,
) -> None:
    run = _run(db, RunStatus.QUEUED)

    apply_backend_status(
        db, run, JobStatusResponse(job_id="x", state="exited", exit_code=0)
    )
    db.commit()

    row = _reload(run.id)
    assert row.status is RunStatus.RUNNING
    assert row.started_at is not None
    assert row.completed_at is None


def test_exited_report_never_writes_a_terminal(db: Session) -> None:
    """The flow's finalize is the only terminal writer, after the pull."""
    run = _run(db, RunStatus.RUNNING)

    apply_backend_status(
        db, run, JobStatusResponse(job_id="x", state="exited", exit_code=0)
    )
    db.commit()

    row = _reload(run.id)
    assert row.status is RunStatus.RUNNING
    assert row.completed_at is None


# --- transition closes the run's job ------------------------------------------


def _queue_job(db: Session, run: Run) -> None:
    jobs.enqueue(db, "run", run.id, group_key=f"project:{run.project_id}")
    db.commit()


@pytest.mark.parametrize(
    "to",
    sorted(TERMINAL_STATUSES, key=lambda status: status.value),
    ids=lambda status: status.value,
)
def test_terminal_transition_marks_the_open_job_done(
    db: Session, to: RunStatus
) -> None:
    run = _run(db, RunStatus.RUNNING)
    _queue_job(db, run)

    won = transition(db, run.id, to)
    db.commit()

    assert won is not None
    assert jobs.open_job(db, "run", run.id) is None


def test_running_transition_leaves_the_job_open(db: Session) -> None:
    run = _run(db, RunStatus.QUEUED)
    _queue_job(db, run)

    transition(db, run.id, RunStatus.RUNNING)
    db.commit()

    assert jobs.open_job(db, "run", run.id) is not None


def test_losing_terminal_transition_leaves_the_job_alone(db: Session) -> None:
    run = _run(db, RunStatus.CANCELLED)
    _queue_job(db, run)

    lost = transition(db, run.id, RunStatus.FAILED)
    db.commit()

    assert lost is None
    assert jobs.open_job(db, "run", run.id) is not None


def _settle_jobs(db: Session, run_id: uuid.UUID) -> list[Job]:
    return list(
        db.scalars(
            select(Job).where(
                Job.kind == "settle", Job.ref_id == run_id, Job.done_at.is_(None)
            )
        )
    )


@pytest.mark.parametrize(
    "to",
    sorted(TERMINAL_STATUSES, key=lambda status: status.value),
    ids=lambda status: status.value,
)
def test_terminal_transition_of_a_study_run_enqueues_one_settle_job(
    db: Session, to: RunStatus
) -> None:
    run = _study_linked_run(db, RunStatus.RUNNING)

    won = transition(db, run.id, to)
    db.commit()

    assert won is not None
    (job,) = _settle_jobs(db, run.id)
    assert job.group_key == f"run:{run.id}"


def test_terminal_transition_of_a_plain_run_enqueues_no_settle_job(
    db: Session,
) -> None:
    run = _run(db, RunStatus.RUNNING)

    transition(db, run.id, RunStatus.COMPLETED)
    db.commit()

    assert _settle_jobs(db, run.id) == []


def test_losing_transition_of_a_study_run_enqueues_no_settle_job(
    db: Session,
) -> None:
    run = _study_linked_run(db, RunStatus.CANCELLED)

    lost = transition(db, run.id, RunStatus.FAILED)
    db.commit()

    assert lost is None
    assert _settle_jobs(db, run.id) == []
