"""Unit tests for the status mapping tables in services/run_status.py.

Two external vocabularies collapse onto the app's six coarse RunStatus members:
the launcher's job state (server-mode runs) and Prefect's StateType (the
poller, once local runs go through Prefect). The Prefect table is exhaustive
over its source enum, so a new member either lands in the switch below or
fails loudly here instead of silently defaulting somewhere downstream.
"""

import uuid

import pytest
from prefect.client.schemas.objects import StateType

from pypsa_app.backend.models import Project, Run, RunStatus
from pypsa_app.backend.services.run_status import (
    REASON_NONZERO_EXIT,
    REASON_PROCESS_DIED,
    TERMINAL_STATUSES,
    apply_launcher_status,
    apply_progress,
    coarse_from_prefect_state,
)

pytestmark = pytest.mark.prefect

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


# --- apply_launcher_status ---------------------------------------------------


def _run(status: RunStatus) -> Run:
    """A bare, session-less Run row, apply_launcher_status only mutates attributes."""
    return Run(id=uuid.uuid4(), user_id=uuid.uuid4(), workflow="w", status=status)


def test_apply_launcher_status_queued() -> None:
    run = _run(RunStatus.QUEUED)

    fresh_terminal = apply_launcher_status(run, {"job_id": "x", "state": "queued"})

    assert run.status is RunStatus.QUEUED
    assert fresh_terminal is False


def test_apply_launcher_status_running_sets_started_at_once() -> None:
    run = _run(RunStatus.QUEUED)

    fresh_terminal = apply_launcher_status(run, {"job_id": "x", "state": "running"})

    assert run.status is RunStatus.RUNNING
    assert fresh_terminal is False
    assert run.started_at is not None
    first_started_at = run.started_at

    apply_launcher_status(run, {"job_id": "x", "state": "running"})

    assert run.started_at == first_started_at


def test_apply_launcher_status_exited_zero_is_completed() -> None:
    run = _run(RunStatus.RUNNING)

    fresh_terminal = apply_launcher_status(
        run, {"job_id": "x", "state": "exited", "exit_code": 0}
    )

    assert run.status is RunStatus.COMPLETED
    assert fresh_terminal is True
    assert run.exit_code == 0
    assert run.completed_at is not None


def test_apply_launcher_status_exited_nonzero_is_failed() -> None:
    run = _run(RunStatus.RUNNING)

    fresh_terminal = apply_launcher_status(
        run, {"job_id": "x", "state": "exited", "exit_code": 3}
    )

    assert run.status is RunStatus.FAILED
    assert fresh_terminal is True
    assert run.exit_code == 3
    assert run.status_reason == REASON_NONZERO_EXIT.format(code=3)
    assert run.completed_at is not None


def test_apply_launcher_status_exited_none_is_failed_process_died() -> None:
    run = _run(RunStatus.RUNNING)

    fresh_terminal = apply_launcher_status(
        run, {"job_id": "x", "state": "exited", "exit_code": None}
    )

    assert run.status is RunStatus.FAILED
    assert fresh_terminal is True
    assert run.status_reason == REASON_PROCESS_DIED
    assert run.completed_at is not None


def test_apply_launcher_status_exited_from_queued_backfills_started_at() -> None:
    """A run that exits before ever being observed ``running`` (a fast failure,
    or an already-exited status at submit) still gets a ``started_at``, not
    just a ``completed_at``."""
    run = _run(RunStatus.QUEUED)
    assert run.started_at is None

    fresh_terminal = apply_launcher_status(
        run, {"job_id": "x", "state": "exited", "exit_code": 1}
    )

    assert fresh_terminal is True
    assert run.started_at is not None
    assert run.completed_at is not None


def test_apply_launcher_status_a_terminal_row_never_regresses_to_non_terminal() -> None:
    """A stale report arriving after the row settled must not resurrect it."""
    run = _run(RunStatus.CRASHED)

    fresh_terminal = apply_launcher_status(run, {"job_id": "x", "state": "running"})

    assert run.status is RunStatus.CRASHED
    assert fresh_terminal is False


def test_apply_launcher_status_cancelled_never_overwritten_by_exited() -> None:
    """A cancelled remote job SIGTERM-killed before it echoes its exit code
    reports ``exited`` with no exit code on the launcher's next poll. That
    must not flip the row's settled CANCELLED outcome to FAILED."""
    run = _run(RunStatus.CANCELLED)

    fresh_terminal = apply_launcher_status(
        run, {"job_id": "x", "state": "exited", "exit_code": None}
    )

    assert run.status is RunStatus.CANCELLED
    assert fresh_terminal is False


def test_apply_launcher_status_running_never_regresses_to_queued() -> None:
    """The reconcile poller can already have advanced the row to RUNNING off
    the wrapper flow's own Prefect state while the remote job itself is still
    queued. A launcher report of ``queued`` must not walk that back."""
    run = _run(RunStatus.RUNNING)

    fresh_terminal = apply_launcher_status(run, {"job_id": "x", "state": "queued"})

    assert run.status is RunStatus.RUNNING
    assert fresh_terminal is False


def test_apply_launcher_status_fresh_terminal_true_exactly_once() -> None:
    run = _run(RunStatus.RUNNING)

    first = apply_launcher_status(
        run, {"job_id": "x", "state": "exited", "exit_code": 0}
    )
    second = apply_launcher_status(
        run, {"job_id": "x", "state": "exited", "exit_code": 0}
    )

    assert first is True
    assert second is False


def test_apply_launcher_status_copies_git_sha_and_dirty() -> None:
    run = _run(RunStatus.RUNNING)

    apply_launcher_status(
        run,
        {
            "job_id": "x",
            "state": "running",
            "git_sha": "abc123",
            "git_dirty": True,
        },
    )

    assert run.git_sha == "abc123"
    assert run.git_dirty is True


def test_apply_launcher_status_pins_project_workflow_sha_once_for_provisioned() -> None:
    project = Project(id=uuid.uuid4(), user_id=uuid.uuid4(), name="p", path=None)
    run = _run(RunStatus.RUNNING)
    run.project = project

    apply_launcher_status(run, {"job_id": "x", "state": "running", "git_sha": "sha1"})

    assert project.workflow_sha == "sha1"

    apply_launcher_status(run, {"job_id": "x", "state": "running", "git_sha": "sha2"})

    assert project.workflow_sha == "sha1"


def test_apply_launcher_status_never_pins_registered_project() -> None:
    project = Project(id=uuid.uuid4(), user_id=uuid.uuid4(), name="p", path="/some/dir")
    run = _run(RunStatus.RUNNING)
    run.project = project

    apply_launcher_status(run, {"job_id": "x", "state": "running", "git_sha": "sha1"})

    assert project.workflow_sha is None


# --- apply_progress -----------------------------------------------------------


def test_apply_progress_writes_both_counts() -> None:
    run = _run(RunStatus.RUNNING)

    apply_progress(run, 3, 12)

    assert run.jobs_finished == 3
    assert run.total_job_count == 12
