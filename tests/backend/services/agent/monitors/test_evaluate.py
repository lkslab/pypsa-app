"""Arming, evaluating and clearing monitors: the run and clone kinds, the pending
set, `_ref_part` and the frames evaluation publishes."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from tests.backend.services.agent.monitors.helpers import _monitor

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.agent.monitors import Listing


from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import (
    AgentMonitor,
    MonitorKind,
    MonitorState,
    RunStatus,
)
from pypsa_app.backend.schemas.network import NetworkEntry
from pypsa_app.backend.services.agent import monitors as monitors_module
from pypsa_app.backend.services.agent import resume as resume_module
from pypsa_app.backend.services.agent.monitors import evaluate_armed
from pypsa_app.backend.services.agent.session_log import (
    MemorySessionLog,
)
from tests.support.agent import (
    evaluate_monitors,
    session_frames,
)
from tests.support.agent_monitors import (
    add_run,
    add_session,
    add_study_run,
    arm_run,
    fail_job,
)
from tests.support.study import study_for
from tests.support.users import add_project, add_user, editor_access

# --- arm_monitor -------------------------------------------------------------


def test_arm_monitor_is_idempotent_per_session_and_subject(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    subject_id = uuid.uuid4()

    first = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=subject_id,
        name="baseline",
        message="watching the run",
    )
    second = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=subject_id,
        name="baseline",
        message="watching the run again",
    )

    assert first.id == second.id
    with monitors_module.new_session() as fresh:
        assert fresh.query(AgentMonitor).count() == 1


def test_arm_monitor_timeout_above_cap_is_capped(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)

    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=uuid.uuid4(),
        name="baseline",
        message="watching",
        timeout=timedelta(hours=5),
    )

    assert monitor.deadline is not None
    delta = monitor.deadline - monitors_module.utcnow()
    assert delta <= monitors_module.MONITOR_MAX_TIMEOUT
    assert delta > monitors_module.MONITOR_MAX_TIMEOUT - timedelta(minutes=1)


def test_arm_monitor_clone_default_timeout_is_thirty_minutes(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)

    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.CLONE,
        subject_id=uuid.uuid4(),
        name="workflow clone",
        message="watching",
    )

    assert monitor.deadline is not None
    delta = monitor.deadline - monitors_module.utcnow()
    assert delta <= monitors_module.CLONE_DEFAULT_TIMEOUT
    assert delta > monitors_module.CLONE_DEFAULT_TIMEOUT - timedelta(minutes=1)


def test_arm_monitor_run_without_timeout_has_no_deadline(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)

    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=uuid.uuid4(),
        name="baseline",
        message="watching",
    )

    assert monitor.deadline is None


# --- evaluate_monitors: run kind ---------------------------------------------


@pytest.mark.parametrize(
    "status", [RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CRASHED]
)
async def test_evaluate_monitors_run_fires_on_terminal_status(
    db: Session, status: RunStatus
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=status, exit_code=3)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome["status"] == status.value
    assert monitor.outcome["exit_code"] == 3
    assert monitor.settled_at is not None


async def test_evaluate_monitors_run_clears_on_cancelled(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.CANCELLED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.CLEARED
    assert monitor.outcome == {"status": "CANCELLED"}


async def test_evaluate_monitors_run_clears_on_deleted_run(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=uuid.uuid4(),
        name="gone",
        message="watching",
    )

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.CLEARED
    assert monitor.outcome == {"status": "deleted"}


async def test_evaluate_monitors_run_without_deadline_never_expires(
    db: Session,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED


# --- evaluate_monitors: clone kind --------------------------------------------


def _clone_monitor(
    db: Session,
    *,
    state: str | None,
    error: str | None = None,
    sha: str | None = None,
    monkeypatch: pytest.MonkeyPatch,
) -> AgentMonitor:
    """A clone monitor armed on a project whose ``clone_state`` is patched to ``state``.

    A ``None`` state arms on an id that is no project row.
    """
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    if sha is not None:
        project.workflow_sha = sha
        db.commit()
    monkeypatch.setattr(monitors_module, "clone_state", lambda _db, _p: (state, error))
    return monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.CLONE,
        subject_id=uuid.uuid4() if state is None else project.id,
        name="workflow clone",
        message="watching",
    )


async def test_evaluate_monitors_clone_fires_ready_with_the_sha(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = _clone_monitor(db, state="ready", sha="abc1234", monkeypatch=monkeypatch)

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome == {"state": "ready", "sha": "abc1234"}


async def test_evaluate_monitors_clone_fires_failed_with_the_error(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = _clone_monitor(
        db, state="failed", error="clone blew up", monkeypatch=monkeypatch
    )

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome == {"state": "failed", "error": "clone blew up"}


async def test_evaluate_monitors_clone_clears_on_a_missing_project(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = _clone_monitor(db, state=None, monkeypatch=monkeypatch)

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.CLEARED
    assert monitor.outcome == {"state": "missing"}


async def test_evaluate_monitors_clone_clears_on_absent(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = _clone_monitor(db, state="absent", monkeypatch=monkeypatch)

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.CLEARED
    assert monitor.outcome == {"state": "absent"}


async def test_evaluate_monitors_clone_stays_armed_while_cloning(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = _clone_monitor(db, state="cloning", monkeypatch=monkeypatch)

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED


async def test_evaluate_monitors_clone_past_deadline_expires(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = _clone_monitor(db, state="cloning", monkeypatch=monkeypatch)
    monitor.deadline = monitors_module.utcnow() - timedelta(seconds=1)
    db.commit()

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.EXPIRED
    assert monitor.outcome == {"expired": True, "state": "cloning"}
    assert monitor.settled_at is not None


def test_arm_by_subject_arms_the_projects_own_clone_only(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    other = add_project(db, user)
    session = add_session(db, user, project)

    monitor = monitors_module.arm_by_subject(
        db,
        access=editor_access(project, user),
        session=session,
        subject_id=project.id,
        timeout=None,
    )

    assert monitor.kind == MonitorKind.CLONE
    assert monitor.name == monitors_module.WORKFLOW_CLONE_NAME
    assert monitor.message == f"Watching the workflow clone of project {project.id}."
    with pytest.raises(NotFoundError):
        monitors_module.arm_by_subject(
            db,
            access=editor_access(project, user),
            session=session,
            subject_id=other.id,
            timeout=None,
        )


# --- active_monitors: pending (settled, undelivered) monitors ---------------


def test_active_monitors_includes_a_fired_undelivered_monitor_as_pending(
    db: Session,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="a.yaml",
        message="watching",
    )
    monitor.state = MonitorState.FIRED
    monitor.settled_at = monitors_module.utcnow()
    db.commit()

    by_session = monitors_module.active_monitors(db, [session.id])

    assert len(by_session[session.id]) == 1
    response = by_session[session.id][0]
    assert response.id == monitor.id
    assert response.state == "fired"
    assert response.settled_at == monitor.settled_at


def test_active_monitors_includes_an_expired_undelivered_monitor_as_pending(
    db: Session,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="a.yaml",
        message="watching",
    )
    monitor.state = MonitorState.EXPIRED
    monitor.settled_at = monitors_module.utcnow()
    db.commit()

    by_session = monitors_module.active_monitors(db, [session.id])

    assert len(by_session[session.id]) == 1
    assert by_session[session.id][0].state == "expired"


def test_active_monitors_excludes_a_delivered_fired_monitor(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.COMPLETED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="a.yaml",
        message="watching",
    )
    monitor.state = MonitorState.FIRED
    monitor.settled_at = monitors_module.utcnow()
    monitor.delivered_message_id = uuid.uuid4()
    db.commit()

    assert monitors_module.active_monitors(db, [session.id]) == {}


def test_active_monitors_excludes_a_cleared_monitor(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.CANCELLED)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="a.yaml",
        message="watching",
    )
    monitor.state = MonitorState.CLEARED
    monitor.settled_at = monitors_module.utcnow()
    db.commit()

    assert monitors_module.active_monitors(db, [session.id]) == {}


# --- _ref_part ---------------------------------------------------------


def test_ref_part_fired_clone_success_yields_finished_status() -> None:
    created = datetime(2026, 1, 1, tzinfo=UTC)
    settled = datetime(2026, 1, 1, 0, 5, tzinfo=UTC)
    monitor = _monitor(
        kind=MonitorKind.CLONE,
        state=MonitorState.FIRED,
        outcome={"state": "ready", "sha": "abc1234"},
        created_at=created,
        settled_at=settled,
    )

    part = resume_module._ref_part(monitor)

    assert part == {
        "type": "clone-ref",
        "project_id": str(monitor.subject_id),
        "name": "widget",
        "status": "finished",
        "error": None,
        "started_at": created.isoformat(),
        "finished_at": settled.isoformat(),
    }


def test_ref_part_fired_clone_failure_yields_failed_status_and_error() -> None:
    monitor = _monitor(
        kind=MonitorKind.CLONE,
        state=MonitorState.FIRED,
        outcome={"state": "failed", "error": "boom"},
        settled_at=datetime(2026, 1, 1, tzinfo=UTC),
    )

    part = resume_module._ref_part(monitor)

    assert part["status"] == "failed"
    assert part["error"] == "boom"


def test_ref_part_expired_clone_yields_timed_out_status_and_finished_at() -> None:
    settled = datetime(2026, 1, 1, tzinfo=UTC)
    monitor = _monitor(
        kind=MonitorKind.CLONE,
        state=MonitorState.EXPIRED,
        outcome={"expired": True, "state": "cloning"},
        settled_at=settled,
    )

    part = resume_module._ref_part(monitor)

    assert part["status"] == "timed_out"
    assert part["error"] is None
    assert part["finished_at"] == settled.isoformat()


def test_ref_part_run_monitor_yields_unchanged_run_ref_shape_in_every_state() -> None:
    cases = [
        (MonitorState.FIRED, {"status": "COMPLETED", "exit_code": 0}),
        (MonitorState.EXPIRED, {"expired": True, "status": "RUNNING"}),
        (MonitorState.CLEARED, {"status": "CANCELLED"}),
    ]
    for state, outcome in cases:
        monitor = _monitor(
            kind=MonitorKind.RUN, state=state, outcome=outcome, name="a.yaml"
        )

        part = resume_module._ref_part(monitor)

        assert part == {
            "type": "run-ref",
            "run_id": str(monitor.subject_id),
            "name": "a.yaml",
        }


# --- evaluate_monitors: the log ----------------------------------------------


async def _events(log: MemorySessionLog, session_id: uuid.UUID) -> list[str]:
    return [f.event for f in await session_frames(log, session_id)]


async def test_a_fired_run_publishes_one_monitors_frame_with_the_pending_row(
    db: Session,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.COMPLETED)
    arm_run(db, session, run)
    log = MemorySessionLog()

    await evaluate_monitors(log)

    frames = await session_frames(log, session.id)
    assert [f.event for f in frames] == ["monitors"]
    listed = json.loads(frames[0].data)["monitors"]
    assert [m["state"] for m in listed] == ["fired"]


async def test_a_clear_and_an_expiry_publish(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    cleared = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.CANCELLED)
    arm_run(db, cleared, run)
    expired = add_session(db, user, project)
    monitor = _clone_monitor(db, state="cloning", monkeypatch=monkeypatch)
    monitor.session_id = expired.id
    monitor.deadline = monitors_module.utcnow() - timedelta(seconds=1)
    db.commit()
    log = MemorySessionLog()

    await evaluate_monitors(log)

    assert await _events(log, cleared.id) == ["monitors"]
    assert await _events(log, expired.id) == ["monitors"]


async def test_a_pass_without_a_transition_publishes_nothing(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    arm_run(db, session, run)
    log = MemorySessionLog()

    await evaluate_monitors(log)

    assert await _events(log, session.id) == []


async def test_an_early_wake_stamp_alone_publishes_nothing(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    monitor = arm_run(db, session, run)
    fail_job(db, run)
    log = MemorySessionLog()

    await evaluate_monitors(log)

    db.refresh(monitor)
    assert monitor.early_fired_at is not None
    assert await _events(log, session.id) == []


async def test_two_sessions_changing_in_one_pass_each_get_a_frame(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    first = add_session(db, user, project)
    second = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.COMPLETED)
    arm_run(db, first, run)
    arm_run(db, second, run)
    log = MemorySessionLog()

    await evaluate_monitors(log)

    assert await _events(log, first.id) == ["monitors"]
    assert await _events(log, second.id) == ["monitors"]


# --- delivery wait: a passing study run holds for its verify records ----------


def _delivery_monitor(
    db: Session,
    states: dict[str, str],
    *,
    verdict: str = "pass",
    settled_ago: timedelta = timedelta(minutes=1),
    verify: list[dict[str, str]] | None = None,
) -> tuple[AgentMonitor, Listing]:
    """An armed monitor on a COMPLETED study run, and a listing showing `states`."""
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(
        db,
        project=project,
        study_id=study_for(db, session).id,
        configfile="bundle.yaml",
    )
    add_study_run(
        db,
        session,
        run,
        verdict=verdict,
        verify=verify if verify is not None else [{"stage": "solved", "path": "a.nc"}],
        settled_at=datetime.now(UTC).replace(tzinfo=None) - settled_ago,
    )
    entries = [
        NetworkEntry(
            path=path,
            state=state,
            name=path,
            error="boom" if state == "failed" else None,
            # The real scan stamps a run id on ready entries only.
            run_id=run.id if state == "ready" else None,
            origin="workflow",
        )
        for path, state in states.items()
    ]
    return arm_run(db, session, run), lambda *_: entries


def test_a_passing_study_run_stays_armed_while_a_record_converts(
    db: Session,
) -> None:
    monitor, listing = _delivery_monitor(db, {"a.nc": "converting"})

    evaluate_armed(listing=listing)

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED


def test_a_passing_study_run_with_no_listing_entry_stays_armed(
    db: Session,
) -> None:
    monitor, listing = _delivery_monitor(db, {})

    evaluate_armed(listing=listing)

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED


def test_a_passing_study_run_fires_with_each_state_once_all_are_settled(
    db: Session,
) -> None:
    monitor, listing = _delivery_monitor(
        db,
        {"a.nc": "ready", "b.nc": "failed"},
        verify=[
            {"stage": "solved", "path": "a.nc"},
            {"stage": "collected", "path": "b.nc"},
        ],
    )

    evaluate_armed(listing=listing)

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome["records"] == [
        {"path": "a.nc", "stage": "solved", "state": "ready", "error": None},
        {"path": "b.nc", "stage": "collected", "state": "failed", "error": "boom"},
    ]


def test_a_passing_study_run_fires_at_the_wait_cap_with_converting(
    db: Session,
) -> None:
    monitor, listing = _delivery_monitor(
        db,
        {},
        settled_ago=monitors_module.DELIVERY_WAIT + timedelta(seconds=1),
    )

    evaluate_armed(listing=listing)

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome["records"] == [
        {"path": "a.nc", "stage": "solved", "state": "converting", "error": None}
    ]


@pytest.mark.parametrize("verdict", ["fail", "transient", "infra-error"])
def test_a_study_run_with_another_verdict_fires_at_once(
    db: Session, verdict: str
) -> None:
    monitor, listing = _delivery_monitor(db, {"a.nc": "converting"}, verdict=verdict)

    evaluate_armed(listing=listing)

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert "records" not in monitor.outcome


def test_a_pass_without_verify_networks_fires_at_once(db: Session) -> None:
    monitor, listing = _delivery_monitor(db, {}, verify=[])

    evaluate_armed(listing=listing)

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert "records" not in monitor.outcome
