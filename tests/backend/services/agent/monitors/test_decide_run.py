"""The run monitor's transition rules, as a table over `decide_run`."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from pypsa_app.backend.models import (
    AgentMonitor,
    MonitorKind,
    MonitorState,
    Run,
    RunStatus,
    StudyRun,
)
from pypsa_app.backend.services.agent.monitors import (
    DELIVERY_WAIT,
    RunDecision,
    decide_run,
)
from tests.backend.services.agent.monitors.helpers import _monitor

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
STUDY = uuid.uuid4()
VERIFY = [{"path": "results/n.nc", "stage": "solve"}]
CONVERTING = [
    {"path": "results/n.nc", "stage": "solve", "state": "converting", "error": None}
]
READY = [{"path": "results/n.nc", "stage": "solve", "state": "ready", "error": None}]


def _never() -> Any:
    raise AssertionError("lazy reader must not be called")


def _run(status: RunStatus, *, study: bool = False) -> Run:
    return Run(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        workflow="pypsa-eur",
        status=status,
        exit_code=None if status is RunStatus.RUNNING else 1,
        status_reason=None,
        study_id=STUDY if study else None,
    )


def _study_run(
    verdict: str | None,
    *,
    verify: list[dict[str, str]] | None = None,
    settled_at: datetime | None = NOW,
) -> StudyRun:
    return StudyRun(
        run_id=uuid.uuid4(),
        study_id=STUDY,
        bundle={},
        verify=verify or [],
        verdict=verdict,
        settled_at=settled_at,
    )


def _armed(
    *, deadline: datetime | None = None, early_fired_at: datetime | None = None
) -> AgentMonitor:
    monitor = _monitor(kind=MonitorKind.RUN, state=MonitorState.ARMED, outcome=None)
    monitor.deadline = deadline
    monitor.early_fired_at = early_fired_at
    return monitor


def _fired(status: str, **extra: Any) -> RunDecision:
    return RunDecision(
        MonitorState.FIRED,
        {"status": status, "exit_code": 1, "status_reason": None, **extra},
    )


PAST = NOW - timedelta(seconds=1)
FUTURE = NOW + timedelta(hours=1)
STAY = RunDecision(None)


@pytest.mark.parametrize(
    ("run", "study_run", "monitor", "records", "failed", "expected"),
    [
        (
            None,
            None,
            _armed(),
            None,
            None,
            RunDecision(MonitorState.CLEARED, {"status": "deleted"}),
        ),
        (
            _run(RunStatus.CANCELLED),
            None,
            _armed(),
            None,
            None,
            RunDecision(MonitorState.CLEARED, {"status": "CANCELLED"}),
        ),
        (_run(RunStatus.COMPLETED), None, _armed(), None, None, _fired("COMPLETED")),
        (
            _run(RunStatus.FAILED, study=True),
            _study_run("fail"),
            _armed(),
            None,
            None,
            _fired("FAILED"),
        ),
        (
            _run(RunStatus.COMPLETED, study=True),
            _study_run("pass", verify=VERIFY),
            _armed(deadline=FUTURE),
            CONVERTING,
            None,
            STAY,
        ),
        (
            _run(RunStatus.COMPLETED, study=True),
            _study_run(
                "pass",
                verify=VERIFY,
                settled_at=NOW - DELIVERY_WAIT - timedelta(seconds=1),
            ),
            _armed(deadline=FUTURE),
            CONVERTING,
            None,
            _fired("COMPLETED", records=CONVERTING),
        ),
        (
            _run(RunStatus.COMPLETED, study=True),
            _study_run("pass", verify=VERIFY),
            _armed(deadline=FUTURE),
            READY,
            None,
            _fired("COMPLETED", records=READY),
        ),
        (
            _run(RunStatus.CRASHED, study=True),
            _study_run("infra", verify=VERIFY),
            _armed(),
            None,
            None,
            _fired("CRASHED"),
        ),
        (
            _run(RunStatus.COMPLETED, study=True),
            None,
            _armed(deadline=PAST),
            None,
            None,
            STAY,
        ),
        (
            _run(RunStatus.FAILED, study=True),
            _study_run(None, settled_at=None),
            _armed(deadline=PAST),
            None,
            None,
            STAY,
        ),
        (_run(RunStatus.RUNNING), None, _armed(deadline=FUTURE), None, False, STAY),
        (
            _run(RunStatus.RUNNING),
            None,
            _armed(deadline=PAST),
            None,
            False,
            RunDecision(MonitorState.EXPIRED, {"expired": True, "status": "RUNNING"}),
        ),
        (
            _run(RunStatus.RUNNING),
            None,
            _armed(deadline=FUTURE),
            None,
            True,
            RunDecision(None, stamp_early=True),
        ),
        (
            _run(RunStatus.RUNNING),
            None,
            _armed(deadline=PAST),
            None,
            True,
            RunDecision(
                MonitorState.EXPIRED,
                {"expired": True, "status": "RUNNING"},
                stamp_early=True,
            ),
        ),
        (
            _run(RunStatus.RUNNING),
            None,
            _armed(deadline=FUTURE, early_fired_at=PAST),
            None,
            None,
            STAY,
        ),
    ],
    ids=[
        "deleted",
        "cancelled",
        "plain-fire",
        "study-fire-with-verdict",
        "pass-holds-converting",
        "pass-fires-at-wait-cap",
        "pass-fires-settled",
        "other-verdict-fires",
        "verdict-row-missing-stays",
        "verdict-none-past-deadline-stays",
        "live-below-deadline",
        "live-expires",
        "failed-job-stamps",
        "failed-job-stamps-and-expires",
        "already-stamped-no-query",
    ],
)
def test_decide_run(
    *,
    run: Run | None,
    study_run: StudyRun | None,
    monitor: AgentMonitor,
    records: list[dict[str, Any]] | None,
    failed: bool | None,
    expected: RunDecision,
) -> None:
    """A `None` reader must not be read, a set one is read at most once."""
    calls = {"records": 0, "failed": 0}

    def read_records() -> list[dict[str, Any]]:
        calls["records"] += 1
        return records if records is not None else _never()

    def read_failed() -> bool:
        calls["failed"] += 1
        return failed if failed is not None else _never()

    before = (monitor.state, monitor.outcome, monitor.early_fired_at)

    assert (
        decide_run(run, study_run, monitor, NOW, read_records, read_failed) == expected
    )
    assert calls["records"] <= 1
    assert calls["failed"] <= 1
    assert (monitor.state, monitor.outcome, monitor.early_fired_at) == before
