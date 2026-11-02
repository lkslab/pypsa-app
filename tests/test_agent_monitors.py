"""The monitor state machine and its outcome prose.

``evaluate_armed`` (``services/agent/monitors.py``) owns arming, firing, expiring,
clearing, the early wake and enqueueing each session's ``delivery`` job. The delivery
body and the inline fold are in ``test_monitor_delivery.py``.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import func, select

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

    from tests.helpers.agent import OpenedTurn

from pypsa_app.backend import jobs as jobs_module
from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    Job,
    MonitorKind,
    MonitorState,
    Project,
    Run,
    RunJob,
    RunJobCauseClass,
    RunJobStatus,
    RunStatus,
    StudyRun,
    utcnow,
)
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent import monitors as monitors_module
from pypsa_app.backend.services.agent import outcomes as outcomes_module
from pypsa_app.backend.services.agent import resume as resume_module
from pypsa_app.backend.services.agent import session as session_module
from pypsa_app.backend.services.agent.monitors import clear_monitor
from pypsa_app.backend.services.agent.session_log import (
    MemorySessionLog,
)
from pypsa_app.backend.services.networks import scan as scan_module
from pypsa_app.backend.services.runs import storage
from pypsa_app.backend.services.runs.record import apply_events
from pypsa_app.backend.workdir.paths import project_dir
from runner.events import parse_events
from runner.plugin.snakemake_logger_plugin_pypsa_app import (
    LogHandler,
    LogHandlerSettings,
)
from tests.helpers.agent import (
    capture_opened_turns,
    evaluate_monitors,
    open_interactive,
    session_frames,
)
from tests.helpers.agent_llm import seed_agent_models
from tests.helpers.agent_monitors import (
    add_run,
    add_session,
    add_study_run,
    arm_run,
    fail_job,
)
from tests.helpers.networks import add_network as _add_network
from tests.helpers.study import study_for
from tests.helpers.users import add_project, add_user, editor_access


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory()


def add_message(
    db: Session,
    session: AgentSession,
    *,
    role: str = "assistant",
    status: str,
) -> AgentMessage:
    parts: dict[str, Any] = {"version": 1, "parts": []}
    message = AgentMessage(session_id=session.id, role=role, parts=parts, status=status)
    db.add(message)
    db.commit()
    return message


def add_network(*, project: Project, run: Run, name: str) -> str:
    return _add_network(project, name=name, source_run_id=run.id)


def _capture_start_turn(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> list[OpenedTurn]:
    return capture_opened_turns(monkeypatch)


def _make_ready(db: Session) -> None:
    """Store a usable model config, the precondition `open_interactive_turn` checks
    (through `agent_capability`) before it will open a turn at all."""
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
    seed_agent_models(db, "m1")


# --- arm_monitor -------------------------------------------------------------


def test_arm_monitor_is_idempotent_per_session_and_subject(
    app: FastAPI, db: Session
) -> None:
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


def test_arm_monitor_timeout_above_cap_is_capped(app: FastAPI, db: Session) -> None:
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


def test_arm_monitor_clone_default_timeout_is_thirty_minutes(
    app: FastAPI, db: Session
) -> None:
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


def test_arm_monitor_run_without_timeout_has_no_deadline(
    app: FastAPI, db: Session
) -> None:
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
    app: FastAPI, db: Session, status: RunStatus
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


async def test_evaluate_monitors_run_clears_on_cancelled(
    app: FastAPI, db: Session
) -> None:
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


async def test_evaluate_monitors_run_clears_on_deleted_run(
    app: FastAPI, db: Session
) -> None:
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
    app: FastAPI, db: Session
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
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = _clone_monitor(db, state="ready", sha="abc1234", monkeypatch=monkeypatch)

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome == {"state": "ready", "sha": "abc1234"}


async def test_evaluate_monitors_clone_fires_failed_with_the_error(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = _clone_monitor(
        db, state="failed", error="clone blew up", monkeypatch=monkeypatch
    )

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome == {"state": "failed", "error": "clone blew up"}


async def test_evaluate_monitors_clone_clears_on_a_missing_project(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = _clone_monitor(db, state=None, monkeypatch=monkeypatch)

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.CLEARED
    assert monitor.outcome == {"state": "missing"}


async def test_evaluate_monitors_clone_clears_on_absent(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = _clone_monitor(db, state="absent", monkeypatch=monkeypatch)

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.CLEARED
    assert monitor.outcome == {"state": "absent"}


async def test_evaluate_monitors_clone_stays_armed_while_cloning(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = _clone_monitor(db, state="cloning", monkeypatch=monkeypatch)

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED


async def test_evaluate_monitors_clone_past_deadline_expires(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = _clone_monitor(db, state="cloning", monkeypatch=monkeypatch)
    monitor.deadline = monitors_module.utcnow() - timedelta(seconds=1)
    db.commit()

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.EXPIRED
    assert monitor.outcome == {"expired": True, "state": "cloning"}
    assert monitor.settled_at is not None


def test_arm_by_subject_arms_the_projects_own_clone_only(
    app: FastAPI, db: Session
) -> None:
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
    app: FastAPI, db: Session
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
    app: FastAPI, db: Session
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


def test_active_monitors_excludes_a_delivered_fired_monitor(
    app: FastAPI, db: Session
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
    monitor.delivered_message_id = uuid.uuid4()
    db.commit()

    assert monitors_module.active_monitors(db, [session.id]) == {}


def test_active_monitors_excludes_a_cleared_monitor(app: FastAPI, db: Session) -> None:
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


# --- live_message_ids -------------------------------------------------------


def test_live_message_ids_maps_only_sessions_with_a_streaming_row(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    streaming_session = add_session(db, user, project)
    idle_session = add_session(db, user, project)
    complete_session = add_session(db, user, project)
    live_message = add_message(db, streaming_session, status="streaming")
    add_message(db, complete_session, status="complete")

    result = session_module.live_message_ids(
        db, [streaming_session.id, idle_session.id, complete_session.id]
    )

    assert result == {streaming_session.id: live_message.id}


def test_live_message_ids_empty_input_returns_empty_dict(db: Session) -> None:
    assert session_module.live_message_ids(db, []) == {}


# --- _ref_part ---------------------------------------------------------


def _monitor(
    *,
    kind: MonitorKind,
    state: MonitorState,
    outcome: dict[str, Any] | None,
    name: str = "widget",
    created_at: datetime | None = None,
    settled_at: datetime | None = None,
) -> AgentMonitor:
    return AgentMonitor(
        id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        subject_id=uuid.uuid4(),
        kind=kind,
        name=name,
        message="watching",
        state=state,
        outcome=outcome,
        created_at=created_at or datetime(2026, 1, 1, tzinfo=UTC),
        settled_at=settled_at,
    )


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


# --- fired run text ------------------------------------------------------


def test_run_outcome_text_includes_networks_bundle_and_log_tail(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(
        db,
        project=project,
        status=RunStatus.FAILED,
        exit_code=1,
        study_id=study_for(db, session).id,
        configfile="bundle.yaml",
    )
    net = add_network(project=project, run=run, name="base")
    storage.append_console(run.id, "line one\nboom: it failed\n")

    add_study_run(db, session, run, verdict="pass")
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="bundle.yaml",
        message="watching",
    )

    monitor.state = MonitorState.FIRED
    monitor.outcome = {"status": "FAILED", "exit_code": 1, "status_reason": None}
    db.commit()

    text = outcomes_module.outcome_text(db, monitor)

    assert "Networks from this run:" in text
    assert f':network{{id="{net}"}} (base)' in text
    assert "Bundle verdict: pass" in text
    assert "boom: it failed" in text


def test_run_outcome_text_does_not_enqueue_or_commit_reconcile_work(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.COMPLETED, exit_code=0)
    add_network(project=project, run=run, name="base")
    # A source no verdict covers is due, which the listing used to enqueue.
    source = project_dir(project) / "networks" / "new.nc"
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(b"x")
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="a.yaml",
        message="watching",
    )
    monitor.state = MonitorState.FIRED
    monitor.outcome = {"status": "COMPLETED", "exit_code": 0, "status_reason": None}
    db.commit()

    def boom(*args: object, **kwargs: object) -> bool:
        raise AssertionError("the claim's transaction must not enqueue or commit")

    monkeypatch.setattr(scan_module, "enqueue_reconcile", boom)

    text = outcomes_module.outcome_text(db, monitor)

    assert "Networks from this run:" in text


@pytest.mark.parametrize(
    ("verdict", "pointer"),
    [
        ("transient", "absent"),
        ("infra-error", "absent"),
        ("fail", "present"),
        ("pass", "present"),
    ],
)
def test_run_outcome_text_points_at_the_diagnostician_by_bundle_verdict(
    app: FastAPI,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    verdict: str,
    pointer: str,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(
        db,
        project=project,
        status=RunStatus.FAILED,
        exit_code=1,
        study_id=study_for(db, session).id,
        configfile="bundle.yaml",
    )
    add_study_run(db, session, run, verdict=verdict)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="bundle.yaml",
        message="watching",
    )
    monitor.state = MonitorState.FIRED
    monitor.outcome = {"status": "FAILED", "exit_code": 1, "status_reason": None}
    db.commit()

    text = outcomes_module.outcome_text(db, monitor)

    assert ('delegate(agent="diagnostician"' in text) == (pointer == "present")
    assert f"get_run_status({run.id})" in text


def test_run_outcome_text_log_tail_degrades_without_a_log_file(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.CRASHED, exit_code=None)
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )
    monitor.state = MonitorState.FIRED
    monitor.outcome = {"status": "CRASHED", "exit_code": None, "status_reason": None}
    db.commit()

    text = outcomes_module.outcome_text(db, monitor)

    assert "logs unavailable" in text


def _fired_run_monitor(db: Session, run: Run, session: AgentSession) -> AgentMonitor:
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )
    monitor.state = MonitorState.FIRED
    monitor.outcome = {"status": run.status.name, "exit_code": 1}
    db.commit()
    return monitor


_CACHE_TRACEBACK = (
    "Traceback (most recent call last):\n"
    '  File "/env/snakemake/caching/local.py", line 118, in fetch\n'
    "    os.symlink(cachefile, outputfile)\n"
    "FileExistsError: [Errno 17] File exists: 'base.nc'"
)


def test_run_outcome_text_leads_with_the_plugins_paired_exception(
    app: FastAPI, db: Session, tmp_path
) -> None:
    """Snakemake's real record order, ERROR (class name only, traceback as
    message) then JOB_ERROR, through the plugin, the projection and the text."""

    def _record(event: str, msg: str, **extra: object) -> logging.LogRecord:
        record = logging.LogRecord("snakemake", logging.ERROR, "", 0, msg, (), None)
        record.event = event  # type: ignore[attr-defined]
        for key, value in extra.items():
            setattr(record, key, value)
        return record

    events_path = tmp_path / "events.jsonl"
    handler = LogHandler(
        common_settings=object(),  # type: ignore[arg-type]
        settings=LogHandlerSettings(events=str(events_path)),
    )
    handler.emit(_record("job_info", "", jobid=4, rule_name="base_network"))
    handler.emit(_record("error", _CACHE_TRACEBACK, exception="FileExistsError"))
    handler.emit(
        _record(
            "job_error",
            "Error in rule base_network:",
            jobid=4,
            rule_name="base_network",
        )
    )
    handler.close()

    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.FAILED, exit_code=1)
    storage.append_console(run.id, "WARNING: harmless pypsa warning\n")
    apply_events(db, run, parse_events(events_path.read_text()))
    db.commit()

    text = outcomes_module.outcome_text(db, _fired_run_monitor(db, run, session))

    body = text.split("\n\n", 1)[1]
    assert body.startswith(
        "Failed jobs:\n- base_network (jobid 4): FileExistsError: [Errno 17] "
        "File exists: 'base.nc' @ /env/snakemake/caching/local.py:118"
    )
    assert "harmless pypsa warning" not in text
    assert "Recent logs:" not in text
    assert (
        f'Call delegate(agent="diagnostician", brief="Diagnose failed run {run.id}.") '
        "to find the cause and prepare a fix."
    ) in text
    assert text.endswith(
        f"Call get_run_status({run.id}) for each failed job's details."
    )
    assert _reload_run(db, run).error == (
        "FileExistsError: [Errno 17] File exists: 'base.nc'"
    )


def _reload_run(db: Session, run: Run) -> Run:
    db.expire_all()
    return db.get(Run, run.id)


def test_run_outcome_text_keeps_the_tail_when_an_enriched_job_has_no_cause(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.FAILED, exit_code=1)
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=2,
            rule="write_output",
            status=RunJobStatus.FAILED,
            error_message="Error in rule write_output:",
            traceback="== tail of logs/w.log (last 4096 bytes) ==\nnothing useful",
        )
    )
    db.commit()
    storage.append_console(run.id, "fixture workflow: failing on purpose\n")

    text = outcomes_module.outcome_text(db, _fired_run_monitor(db, run, session))

    assert "- write_output (jobid 2): no exception captured" in text
    assert "Recent logs:" in text


def test_run_outcome_text_keeps_the_tail_when_no_job_has_an_exception(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.FAILED, exit_code=1)
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=2,
            rule="write_output",
            status=RunJobStatus.FAILED,
            error_message="Error in rule write_output:",
        )
    )
    db.commit()
    storage.append_console(run.id, "fixture workflow: failing on purpose\n")

    text = outcomes_module.outcome_text(db, _fired_run_monitor(db, run, session))

    assert "- write_output (jobid 2): no exception captured" in text
    assert "Recent logs:" in text
    assert "failing on purpose" in text
    assert "get_run_status" in text


def test_run_outcome_text_crashed_run_without_jobs_keeps_the_tail(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.CRASHED, exit_code=None)
    storage.append_console(
        run.id, "".join(f"line {n}\n" for n in range(50)) + "snakemake died\n"
    )

    text = outcomes_module.outcome_text(db, _fired_run_monitor(db, run, session))

    assert "Failed jobs:" not in text
    assert "snakemake died" in text
    assert "line 20" not in text
    assert "line 21" in text


# --- bundle runs wait for their verdict row ------------------------------------


async def test_a_bundle_run_without_a_verdict_row_stays_armed_until_it_exists(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(
        db,
        project=project,
        status=RunStatus.COMPLETED,
        study_id=study_for(db, session).id,
    )
    monitor = arm_run(db, session, run)

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED
    assert jobs_module.open_job(db, "delivery", session.id) is None

    row = add_study_run(db, session, run)
    await evaluate_monitors(MemorySessionLog())
    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED

    row.verdict = "pass"
    db.commit()
    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome["status"] == "COMPLETED"


async def test_a_plain_run_fires_on_status_alone(app: FastAPI, db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.COMPLETED)
    monitor = arm_run(db, session, run)

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED


async def test_a_bundle_run_awaiting_its_verdict_does_not_expire_at_the_deadline(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(
        db,
        project=project,
        status=RunStatus.FAILED,
        study_id=study_for(db, session).id,
    )
    monitor = arm_run(db, session, run)
    monitor.deadline = utcnow() - timedelta(seconds=1)
    db.commit()

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED


# --- early wake on the first failed job ------------------------------------


def _monitor_rows(db: Session, run: Run) -> list[AgentMonitor]:
    return list(
        db.scalars(select(AgentMonitor).where(AgentMonitor.subject_id == run.id))
    )


async def test_first_failed_job_stamps_early_fired_at_on_the_one_row(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    monitor = arm_run(db, session, run)

    await evaluate_monitors(MemorySessionLog())
    db.refresh(monitor)
    assert monitor.early_fired_at is None

    fail_job(db, run)
    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED
    assert monitor.outcome is None
    stamped = monitor.early_fired_at
    assert stamped is not None
    assert monitor.early_delivered_message_id is None
    assert _monitor_rows(db, run) == [monitor]


async def test_a_second_tick_stamps_nothing_more(app: FastAPI, db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    monitor = arm_run(db, session, run)
    fail_job(db, run)
    await evaluate_monitors(MemorySessionLog())
    db.refresh(monitor)
    first = monitor.early_fired_at

    fail_job(db, run, job_id=3)
    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.early_fired_at == first
    assert _monitor_rows(db, run) == [monitor]
    assert db.scalar(select(func.count()).select_from(Job)) == 1


async def test_the_terminal_status_fires_the_row_after_the_early_wake(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    monitor = arm_run(db, session, run)
    fail_job(db, run)
    await evaluate_monitors(MemorySessionLog())

    run.status = RunStatus.FAILED
    run.exit_code = 1
    db.commit()
    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.outcome["status"] == "FAILED"
    assert monitor.early_fired_at is not None
    assert _monitor_rows(db, run) == [monitor]


async def test_a_terminal_in_the_same_tick_fires_the_row_with_no_early_stamp(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.FAILED, exit_code=1)
    monitor = arm_run(db, session, run)
    fail_job(db, run)

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.early_fired_at is None


async def test_arm_by_subject_row_gets_the_early_wake(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    monitor = monitors_module.arm_by_subject(
        db,
        access=editor_access(project, user),
        session=session,
        subject_id=run.id,
        timeout=None,
    )
    fail_job(db, run)

    await evaluate_monitors(MemorySessionLog())

    db.refresh(monitor)
    assert monitor.early_fired_at is not None


# --- evaluate enqueues the deliveries -----------------------------------------


async def test_evaluate_enqueues_one_delivery_per_session_with_a_pending_wake(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    waking = add_session(db, user, project)
    other = add_session(db, user, project)
    quiet = add_session(db, user, project)
    for session in (waking, waking, other):
        arm_run(db, session, add_run(db, project=project, status=RunStatus.COMPLETED))
    arm_run(db, quiet, add_run(db, project=project, status=RunStatus.RUNNING))

    await evaluate_monitors(MemorySessionLog())
    await evaluate_monitors(MemorySessionLog())

    queued = db.scalars(select(Job).where(Job.kind == "delivery")).all()
    assert sorted(job.ref_id for job in queued) == sorted([waking.id, other.id])
    assert {job.group_key for job in queued} == {
        f"session:{waking.id}",
        f"session:{other.id}",
    }


async def test_evaluate_enqueues_nothing_for_a_session_with_an_open_delivery(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    arm_run(db, session, add_run(db, project=project, status=RunStatus.COMPLETED))
    jobs_module.enqueue(db, "delivery", session.id, group_key=f"session:{session.id}")
    db.commit()

    await evaluate_monitors(MemorySessionLog())

    assert db.scalar(select(func.count()).select_from(Job)) == 1


async def test_an_early_wake_enqueues_a_delivery(app: FastAPI, db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    arm_run(db, session, run)
    fail_job(db, run)

    await evaluate_monitors(MemorySessionLog())

    assert jobs_module.open_job(db, "delivery", session.id) is not None


async def test_a_cleared_row_alone_enqueues_no_delivery(
    app: FastAPI, db: Session
) -> None:
    """A cleared note rides the next turn's fold, it never wakes the session."""
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    arm_run(db, session, add_run(db, project=project, status=RunStatus.CANCELLED))

    await evaluate_monitors(MemorySessionLog())

    assert db.scalar(select(func.count()).select_from(Job)) == 0


# --- clone outcome text ---------------------------------------------------


def _clone_text(
    state: MonitorState, outcome: dict[str, Any]
) -> tuple[AgentMonitor, str]:
    monitor = _monitor(
        kind=MonitorKind.CLONE, state=state, outcome=outcome, name="workflow clone"
    )
    return monitor, outcomes_module._clone_outcome_text(monitor)


def test_clone_outcome_text_renders_the_four_sentences() -> None:
    monitor, text = _clone_text(
        MonitorState.FIRED, {"state": "ready", "sha": "abc1234"}
    )
    pid = monitor.subject_id
    assert text == f"Workflow clone of project {pid} finished at commit abc1234."

    _, text = _clone_text(MonitorState.FIRED, {"state": "failed", "error": "boom"})
    assert text.endswith("failed: boom")

    monitor, text = _clone_text(
        MonitorState.EXPIRED, {"expired": True, "state": "cloning"}
    )
    pid = monitor.subject_id
    assert text == (
        f"Monitor {monitor.id} on the workflow clone of project {pid} timed out; "
        f"it is still cloning. Call monitor({pid}) to keep waiting."
    )

    monitor, text = _clone_text(MonitorState.CLEARED, {"state": "absent"})
    pid = monitor.subject_id
    assert text == (
        f"Monitor {monitor.id} on the workflow clone of project {pid} cleared: absent."
    )


def test_open_interactive_turn_queues_the_reply_and_its_job(
    app: FastAPI, db: Session
) -> None:
    _make_ready(db)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)

    spec = open_interactive(db, session, "hi")

    row = db.get(AgentMessage, spec.message_id)
    assert row is not None
    assert row.status == "queued"
    assert jobs_module.open_job(db, "turn", spec.message_id) is not None


def test_clear_monitor_settles_to_cleared_with_json_safe_outcome() -> None:
    monitor = AgentMonitor()
    now = utcnow()

    clear_monitor(monitor, {"id": uuid.uuid4()}, now)

    assert monitor.state == MonitorState.CLEARED
    assert isinstance(monitor.outcome["id"], str)
    assert monitor.settled_at == now


# --- outcomes, verdict block, no row, task failure, early wake ----------------


def _fired_bundle_monitor(
    db: Session, *, verdict: str | None, cause: RunJobCauseClass | None = None
) -> AgentMonitor:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(
        db,
        project=project,
        status=RunStatus.FAILED,
        exit_code=1,
        study_id=study_for(db, session).id,
        configfile="bundle.yaml",
    )
    if verdict is not None:
        add_study_run(db, session, run, verdict=verdict, cause=cause)
    return _fired_run_monitor(db, run, session)


def test_a_fired_bundle_monitor_with_no_row_says_no_settlement_recorded(
    app: FastAPI, db: Session
) -> None:
    monitor = _fired_bundle_monitor(db, verdict=None)

    text = outcomes_module.outcome_text(db, monitor)

    assert "Bundle verdict: infra-error" in text
    assert "Cause: no settlement recorded" in text
    assert 'delegate(agent="diagnostician"' in text


def test_verdict_block_renders_the_cause_then_the_fail_lines() -> None:
    row = StudyRun(
        run_id=uuid.uuid4(),
        verdict="fail",
        cause=RunJobCauseClass.SOLVER,
        findings=[{"level": "fail", "code": "network-missing", "msg": "a.nc"}],
    )

    text = outcomes_module.verdict_block(row)

    assert text.splitlines() == [
        "Bundle verdict: fail",
        "Cause: solver",
        "[FAIL] network-missing: a.nc",
        "-- study-settlement: 0 pass, 0 warn, 1 fail, 0 skip",
    ]


def test_verdict_block_of_a_transient_shows_the_job_cause_text() -> None:
    row = StudyRun(
        run_id=uuid.uuid4(),
        verdict="transient",
        cause=RunJobCauseClass.EXTERNAL_TRANSIENT,
        findings=[
            {
                "level": "warn",
                "code": "external-transient",
                "msg": "HTTP 503 from the data host",
            }
        ],
    )

    text = outcomes_module.verdict_block(row)

    assert text.splitlines() == [
        "Bundle verdict: transient",
        "Cause: HTTP 503 from the data host",
        "[WARN] external-transient: HTTP 503 from the data host",
        "-- study-settlement: 0 pass, 1 warn, 0 fail, 0 skip",
    ]


def test_verdict_block_of_a_cancelled_run_shows_its_reason() -> None:
    row = StudyRun(
        run_id=uuid.uuid4(),
        verdict="infra-error",
        findings=[
            {"level": "warn", "code": "run-cancelled", "msg": "cancelled by user"}
        ],
    )

    text = outcomes_module.verdict_block(row)

    assert text.splitlines() == [
        "Bundle verdict: infra-error",
        "[WARN] run-cancelled: cancelled by user",
        "-- study-settlement: 0 pass, 1 warn, 0 fail, 0 skip",
    ]


def test_verdict_block_of_a_pass_has_no_manifest_line_or_findings() -> None:
    row = StudyRun(run_id=uuid.uuid4(), verdict="pass", findings=[])

    assert outcomes_module.verdict_block(row) == "Bundle verdict: pass"


def test_verdict_block_without_a_row_is_an_infra_error() -> None:
    assert outcomes_module.verdict_block(None).splitlines() == [
        "Bundle verdict: infra-error",
        "Cause: no settlement recorded",
    ]


def test_clone_failure_keys_off_the_failed_state() -> None:
    assert outcomes_module.clone_failure({"state": "failed", "error": "x"}) == (
        True,
        "x",
    )
    assert outcomes_module.clone_failure(
        {"state": "succeeded", "result": {"status": "error", "error": "n"}}
    ) == (False, None)
    assert outcomes_module.clone_failure({"state": "FAILURE"}) == (False, None)


# --- evaluate_monitors: the log ----------------------------------------------


async def _events(log: MemorySessionLog, session_id: uuid.UUID) -> list[str]:
    return [f.event for f in await session_frames(log, session_id)]


async def test_a_fired_run_publishes_one_monitors_frame_with_the_pending_row(
    app: FastAPI, db: Session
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
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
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


async def test_a_pass_without_a_transition_publishes_nothing(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    arm_run(db, session, run)
    log = MemorySessionLog()

    await evaluate_monitors(log)

    assert await _events(log, session.id) == []


async def test_an_early_wake_stamp_alone_publishes_nothing(
    app: FastAPI, db: Session
) -> None:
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


async def test_two_sessions_changing_in_one_pass_each_get_a_frame(
    app: FastAPI, db: Session
) -> None:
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
