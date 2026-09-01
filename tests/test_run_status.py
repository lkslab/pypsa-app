"""Unit tests for the status mapping tables in services/run_status.py.

Two external vocabularies collapse onto the app's six coarse RunStatus members:
Snakedispatch's JobStatus (server-mode runs) and Prefect's StateType (the
poller, once local runs go through Prefect). Both tables are exhaustive over
their source enum, so a new member either lands in the switch below or fails
loudly here instead of silently defaulting somewhere downstream.
"""

import pytest
from prefect.client.schemas.objects import StateType

from pypsa_app.backend.models import RunStatus
from pypsa_app.backend.services.run_status import (
    TERMINAL_STATUSES,
    coarse_from_job_status,
    coarse_from_prefect_state,
)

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
