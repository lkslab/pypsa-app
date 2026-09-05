"""Unit tests for the status mapping tables in services/run_status.py.

Two external vocabularies collapse onto the app's six coarse RunStatus members:
Snakedispatch's JobStatus (server-mode runs) and Prefect's StateType (the
poller, once local runs go through Prefect). Both tables are exhaustive over
their source enum, so a new member either lands in the switch below or fails
loudly here instead of silently defaulting somewhere downstream.
"""

import uuid
from datetime import datetime

import pytest
from prefect.client.schemas.objects import StateType

from pypsa_app.backend.models import Run, RunStatus
from pypsa_app.backend.services.run_status import (
    TERMINAL_STATUSES,
    apply_job_snapshot,
    coarse_from_job_status,
    coarse_from_prefect_state,
)

pytestmark = pytest.mark.prefect

# --- snakedispatch JobStatus -> coarse RunStatus ---------------------------

JOB_STATUS_CASES = [
    ("PENDING", RunStatus.QUEUED),
    ("SETUP", RunStatus.RUNNING),
    ("RUNNING", RunStatus.RUNNING),
    ("COMPLETED", RunStatus.COMPLETED),
    ("FAILED", RunStatus.FAILED),
    ("ERROR", RunStatus.CRASHED),
    ("CANCELLED", RunStatus.CANCELLED),
]


@pytest.mark.parametrize(("job_status", "expected"), JOB_STATUS_CASES)
def test_coarse_from_job_status(job_status: str, expected: RunStatus) -> None:
    assert coarse_from_job_status(job_status) == expected


def test_coarse_from_job_status_unknown_raises() -> None:
    with pytest.raises(ValueError, match="GARBAGE"):
        coarse_from_job_status("GARBAGE")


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


# --- apply_job_snapshot ------------------------------------------------------


def _run(status: RunStatus) -> Run:
    """A bare, session-less Run row: apply_job_snapshot only mutates attributes."""
    return Run(id=uuid.uuid4(), user_id=uuid.uuid4(), workflow="w", status=status)


def test_apply_job_snapshot_a_terminal_row_never_regresses_to_non_terminal() -> None:
    """A stale report arriving after the row settled must not resurrect it."""
    run = _run(RunStatus.FAILED)

    fresh_terminal = apply_job_snapshot(run, {"status": "RUNNING"})

    assert run.status is RunStatus.FAILED
    assert fresh_terminal is False


def test_apply_job_snapshot_terminal_to_terminal_refinement_is_allowed() -> None:
    """A 404 having marked the row CRASHED must not block a later FAILED report."""
    run = _run(RunStatus.CRASHED)

    fresh_terminal = apply_job_snapshot(run, {"status": "FAILED"})

    assert run.status is RunStatus.FAILED
    assert fresh_terminal is False


def test_apply_job_snapshot_running_never_regresses_to_queued() -> None:
    """The reconcile poller can already have advanced the row to RUNNING off
    the wrapper flow's own Prefect state while the remote job itself is still
    PENDING; a job snapshot reporting PENDING must not walk that back to
    QUEUED — a queued-on-HPC job shows RUNNING once its wrapper flow is
    executing."""
    run = _run(RunStatus.RUNNING)

    fresh_terminal = apply_job_snapshot(run, {"status": "PENDING"})

    assert run.status is RunStatus.RUNNING
    assert fresh_terminal is False


def test_apply_job_snapshot_queued_still_advances_to_running() -> None:
    """The forward-only guard between the two non-terminal stages must not
    block a real forward move."""
    run = _run(RunStatus.QUEUED)

    fresh_terminal = apply_job_snapshot(run, {"status": "RUNNING"})

    assert run.status is RunStatus.RUNNING
    assert fresh_terminal is False


def test_apply_job_snapshot_non_terminal_to_terminal_reports_fresh_terminal() -> None:
    run = _run(RunStatus.RUNNING)

    fresh_terminal = apply_job_snapshot(run, {"status": "COMPLETED"})

    assert run.status is RunStatus.COMPLETED
    assert fresh_terminal is True


def test_apply_job_snapshot_syncs_every_field_and_coerces_datetimes() -> None:
    """Every _SYNC_FIELDS member lands on the row, and Snakedispatch's ISO
    timestamp strings are parsed to datetimes (SQLite's DateTime column
    rejects strings outright, postgres would silently accept a raw string)."""
    run = _run(RunStatus.RUNNING)
    job = {
        "status": "RUNNING",
        "workflow": "https://example.invalid/wf.git",
        "configfile": "config/test.yaml",
        "git_ref": "main",
        "git_sha": "abc123",
        "git_dirty": True,
        "exit_code": 0,
        "started_at": "2024-01-02T03:04:05",
        "completed_at": "2024-01-02T03:10:00",
        "total_job_count": 12,
        "jobs_finished": 3,
    }

    fresh_terminal = apply_job_snapshot(run, job)

    assert fresh_terminal is False
    assert run.workflow == job["workflow"]
    assert run.configfile == "config/test.yaml"
    assert run.git_ref == "main"
    assert run.git_sha == "abc123"
    assert run.git_dirty is True
    assert run.exit_code == 0
    assert run.total_job_count == 12
    assert run.jobs_finished == 3
    # Naive on purpose: Snakedispatch's ISO strings carry no offset, and
    # _coerce parses them with fromisoformat as-is.
    assert run.started_at == datetime(2024, 1, 2, 3, 4, 5)  # noqa: DTZ001
    assert run.completed_at == datetime(2024, 1, 2, 3, 10, 0)  # noqa: DTZ001


def test_apply_job_snapshot_unparsable_datetime_becomes_none() -> None:
    run = _run(RunStatus.RUNNING)

    apply_job_snapshot(run, {"started_at": "not-a-date"})

    assert run.started_at is None
