"""The ``delivery`` job body, the inline fold and the bundle settle-to-delivery path.

``evaluate_monitors`` enqueues the jobs, ``deliver`` (``services/agent/resume.py``)
carries a session's pending wakes into one event message and queues the reply, and
``monitor_context`` folds the same notes into a turn the user opened first. The jobs run
through ``drain_jobs`` in place of the worker.
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import func, select, update

from pypsa_app.backend import jobs as jobs_module
from pypsa_app.backend.database import new_session
from pypsa_app.backend.inloop import JobSignals
from pypsa_app.backend.models import (
    AgentMessage,
    AgentMonitor,
    AgentSession,
    Job,
    MonitorState,
    ProjectMember,
    ProjectRole,
    Run,
    RunJob,
    RunJobCauseClass,
    RunJobStatus,
    RunStatus,
    StudyRun,
    User,
    utcnow,
)
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent import monitors as monitors_module
from pypsa_app.backend.services.agent import outcomes as outcomes_module
from pypsa_app.backend.services.agent import resume as resume_module
from pypsa_app.backend.services.agent.monitors import arm_monitor
from pypsa_app.backend.services.agent.session_log import (
    MemorySessionLog,
)
from pypsa_app.backend.services.agent.turn_open import open_interactive_turn
from pypsa_app.backend.services.runs import reconcile, storage
from pypsa_app.backend.services.runs.status import transition
from pypsa_app.worker.jobs.delivery import run_delivery
from tests.support.agent import (
    capture_opened_turns,
    evaluate_monitors,
    open_interactive,
    opened_turn,
    session_frames,
)
from tests.support.agent_llm import seed_agent_models
from tests.support.agent_monitors import add_run, add_session, arm_run, fail_job
from tests.support.jobs import drain_jobs
from tests.support.settings import settings_override
from tests.support.study import local_git_repo, registered_project, study_for, study_run
from tests.support.users import add_member, add_project, add_user

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from fastapi import FastAPI
    from sqlalchemy.orm import Session


def _make_ready(db: Session) -> None:
    """A usable model config, the precondition `open_interactive_turn` checks."""
    runtime_settings.write(db, {"agent_llm_api_key": "sk-test"}, actor="test")
    seed_agent_models(db, "m1")


def _session_rows(db: Session, session: AgentSession) -> list[AgentMessage]:
    db.expire_all()
    return list(
        db.scalars(
            select(AgentMessage)
            .where(AgentMessage.session_id == session.id)
            .order_by(AgentMessage.created_at, AgentMessage.id)
        )
    )


def _event_text(row: AgentMessage) -> str:
    return next(p["text"] for p in row.parts["parts"] if p["type"] == "text")


def _complete_open_rows(db: Session, session: AgentSession) -> None:
    """Finish the session's queued reply and close its turn job, so the next
    delivery can open."""
    for row in _session_rows(db, session):
        if row.status == "queued":
            row.status = "complete"
            jobs_module.mark_done(db, "turn", row.id)
    db.commit()


def _settled_pair(
    db: Session,
) -> tuple[AgentSession, Run, Run, AgentMonitor, AgentMonitor]:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run_a = add_run(
        db, project=project, status=RunStatus.COMPLETED, configfile="a.yaml"
    )
    run_b = add_run(db, project=project, status=RunStatus.FAILED, configfile="b.yaml")
    return (
        session,
        run_a,
        run_b,
        arm_run(db, session, run_a),
        arm_run(db, session, run_b),
    )


def _stamp_after_read(
    monkeypatch: pytest.MonkeyPatch,
    *,
    settled: Sequence[AgentMonitor] = (),
    early: Sequence[AgentMonitor] = (),
) -> list[uuid.UUID]:
    """Make the next ``pending_wakes`` read stale: right after it, another writer
    stamps ``settled`` and ``early`` and commits. Returns the stamps it wrote, filled
    once the read happens."""
    real = resume_module.pending_wakes
    stamps: list[uuid.UUID] = []

    def stale(db_: Session, session_id: uuid.UUID) -> monitors_module.PendingWakes:
        wakes = real(db_, session_id)
        with new_session() as other:
            for monitors, column in (
                (settled, "delivered_message_id"),
                (early, "early_delivered_message_id"),
            ):
                for monitor in monitors:
                    stamp = uuid.uuid4()
                    other.execute(
                        update(AgentMonitor)
                        .where(AgentMonitor.id == monitor.id)
                        .values({column: stamp})
                    )
                    stamps.append(stamp)
            other.commit()
        return wakes

    monkeypatch.setattr(resume_module, "pending_wakes", stale)
    return stamps


# --- deliver ------------------------------------------------------------------


async def test_two_fired_monitors_make_one_event_one_reply_and_one_turn_job(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    turns = capture_opened_turns(monkeypatch)
    session, run_a, run_b, monitor_a, monitor_b = _settled_pair(db)

    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 1

    event, reply = _session_rows(db, session)
    assert (event.role, reply.role, reply.status) == ("event", "assistant", "queued")
    parts = event.parts["parts"]
    assert [p["type"] for p in parts] == ["text", "run-ref", "run-ref"]
    assert {p["run_id"] for p in parts[1:]} == {str(run_a.id), str(run_b.id)}
    text = _event_text(event)
    assert str(run_a.id) in text
    assert str(run_b.id) in text
    assert len(turns) == 1
    assert turns[0].message_id == reply.id
    for monitor in (monitor_a, monitor_b):
        db.refresh(monitor)
        assert monitor.delivered_message_id == event.id
    assert jobs_module.open_job(db, "delivery", session.id) is None
    assert (
        db.scalar(select(func.count()).select_from(Job).where(Job.kind == "turn")) == 1
    )


async def test_an_early_wake_names_the_failed_job_and_leaves_the_row_armed(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    run.agent_session_id = session.id
    run.total_job_count = 10
    run.jobs_finished = 4
    db.commit()
    storage.append_console(run.id, "fixture workflow: failing on purpose\n")
    monitor = arm_run(db, session, run)
    fail_job(db, run)

    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 1

    event, _reply = _session_rows(db, session)
    text = _event_text(event)
    assert (
        f"Run {run.id} ({run.workflow}): a job failed, the run is still RUNNING."
        in text
    )
    assert "- write_output (jobid 2)" in text
    assert "4 of 10 jobs finished." in text
    assert "failing on purpose" in text
    assert f"Call cancel_run({run.id}) to stop it" in text
    assert text.endswith("You will be woken again when it ends.")
    assert [p["type"] for p in event.parts["parts"]] == ["text"]
    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED
    assert monitor.early_delivered_message_id == event.id
    assert monitor.delivered_message_id is None

    # The terminal status wakes the same row a second time, with a second event.
    _complete_open_rows(db, session)
    run.status = RunStatus.FAILED
    run.exit_code = 1
    db.commit()
    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 1

    first, _, second, _ = _session_rows(db, session)
    assert first.id == event.id
    assert "finished with status FAILED" in _event_text(second)
    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED
    assert monitor.delivered_message_id == second.id
    assert monitor.early_delivered_message_id == event.id


async def test_an_early_wake_for_a_run_not_started_by_the_session_says_the_user_cancels(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    arm_run(db, session, run)
    fail_job(db, run)

    await evaluate_monitors(MemorySessionLog())
    drain_jobs(kinds=("delivery",))

    text = _event_text(_session_rows(db, session)[0])
    assert "cancel_run" not in text
    assert "the user can cancel it from the run page." in text


async def test_an_early_wake_and_the_terminal_row_in_one_event_drop_the_cancel_lines(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    run.agent_session_id = session.id
    db.commit()
    arm_run(db, session, run)
    fail_job(db, run)
    await evaluate_monitors(MemorySessionLog())
    # The run ends before the early wake went out.
    run.status = RunStatus.FAILED
    run.exit_code = 1
    db.commit()
    await evaluate_monitors(MemorySessionLog())
    drain_jobs(kinds=("delivery",))

    (event, _reply) = _session_rows(db, session)
    text = _event_text(event)
    assert "finished with status FAILED" in text
    assert "Call cancel_run" not in text
    assert "You will be woken again" not in text
    assert "the run is still" not in text


async def test_the_early_wake_text_carries_the_stored_cause_class(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    arm_run(db, session, run)
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=2,
            rule="write_output",
            status=RunJobStatus.FAILED,
            traceback="== tail of logs/a.log (last 4096 bytes) ==\nsome output\n",
            cause="WorkflowError: HTTP 504",
            cause_class=RunJobCauseClass.EXTERNAL_TRANSIENT,
        )
    )
    db.commit()

    await evaluate_monitors(MemorySessionLog())
    drain_jobs(kinds=("delivery",))

    text = _event_text(_session_rows(db, session)[0])
    assert (
        "- write_output (jobid 2) [external-transient]: WorkflowError: HTTP 504" in text
    )


async def test_a_queued_reply_makes_deliver_close_the_job_and_the_fold_carry_the_notes(
    app: FastAPI, db: Session
) -> None:
    _make_ready(db)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.COMPLETED)
    monitor = arm_run(db, session, run)
    reply_id = uuid.uuid4()
    open_interactive_turn(db, session, "hi", reply_id)

    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 1

    rows = _session_rows(db, session)
    assert [m.role for m in rows] == ["user", "assistant"]
    assert jobs_module.open_job(db, "delivery", session.id) is None
    db.refresh(monitor)
    assert monitor.delivered_message_id is None

    opened = opened_turn(db, reply_id)

    db.refresh(monitor)
    assert opened.monitors["notes"] == [outcomes_module.outcome_text(db, monitor)]
    assert monitor.delivered_message_id == rows[0].id


async def test_a_streaming_session_defers_the_delivery_to_a_later_tick(
    app: FastAPI, db: Session
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    streaming = AgentMessage(
        session_id=session.id, role="assistant", parts={}, status="streaming"
    )
    db.add(streaming)
    db.commit()
    monitor = arm_run(db, session, add_run(db, project=project))

    await evaluate_monitors(MemorySessionLog())
    drain_jobs(kinds=("delivery",))

    assert [m.role for m in _session_rows(db, session)] == ["assistant"]
    db.refresh(monitor)
    assert monitor.delivered_message_id is None

    streaming.status = "complete"
    db.commit()
    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 1

    assert [m.role for m in _session_rows(db, session)] == [
        "assistant",
        "event",
        "assistant",
    ]
    db.refresh(monitor)
    assert monitor.delivered_message_id is not None


@pytest.mark.parametrize("demoted_to", [None, ProjectRole.VIEWER])
async def test_a_delivery_after_the_owner_lost_edit_access_drops_the_monitors(
    app: FastAPI, db: Session, demoted_to: ProjectRole | None
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    editor = add_user(db)
    member = add_member(db, project, editor, ProjectRole.EDITOR)
    session = add_session(db, editor, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    arm_run(db, session, run)

    if demoted_to is None:
        db.delete(member)
    else:
        db.execute(
            update(ProjectMember)
            .where(
                ProjectMember.project_id == project.id,
                ProjectMember.user_id == editor.id,
            )
            .values(role=demoted_to)
        )
    db.commit()
    storage.append_console(run.id, "secret-after-removal marker\n")
    run.status = RunStatus.FAILED
    run.exit_code = 1
    db.commit()

    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 1

    assert _session_rows(db, session) == []
    remaining = db.scalar(
        select(func.count())
        .select_from(AgentMonitor)
        .where(AgentMonitor.session_id == session.id)
    )
    assert remaining == 0
    assert jobs_module.open_job(db, "delivery", session.id) is None


def test_a_gone_session_only_closes_the_job(app: FastAPI, db: Session) -> None:
    session_id = uuid.uuid4()
    jobs_module.enqueue(db, "delivery", session_id, group_key=f"session:{session_id}")
    db.commit()

    assert drain_jobs(kinds=("delivery",)) == 1

    assert jobs_module.open_job(db, "delivery", session_id) is None
    assert db.scalar(select(func.count()).select_from(AgentMessage)) == 0


async def test_a_rendering_failure_degrades_one_line_and_still_delivers(
    app: FastAPI,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    session, run_a, run_b, monitor_a, _ = _settled_pair(db)
    real = resume_module.outcome_text

    def flaky(db_: Session, monitor: AgentMonitor) -> str:
        if monitor.id == monitor_a.id:
            msg = "boom"
            raise RuntimeError(msg)
        return real(db_, monitor)

    monkeypatch.setattr(resume_module, "outcome_text", flaky)
    await evaluate_monitors(MemorySessionLog())
    with caplog.at_level(logging.WARNING):
        assert drain_jobs(kinds=("delivery",)) == 1

    event, _reply = _session_rows(db, session)
    text = _event_text(event)
    assert (
        f"Monitor {monitor_a.id} on run {monitor_a.name} ({run_a.id}) settled; "
        "call get_run_status or monitor for details."
    ) in text
    assert f"Run {run_b.id} finished with status FAILED" in text
    assert any(
        r.exc_info is not None and getattr(r, "monitor_id", None) == str(monitor_a.id)
        for r in caplog.records
    )
    db.refresh(monitor_a)
    assert monitor_a.delivered_message_id == event.id


async def test_an_unexpected_failure_rolls_back_and_leaves_the_job_open(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, _, _, monitor_a, _ = _settled_pair(db)
    await evaluate_monitors(MemorySessionLog())

    def boom(*_args: object, **_kwargs: object) -> None:
        msg = "boom"
        raise RuntimeError(msg)

    monkeypatch.setattr(resume_module, "open_spec", boom)
    with pytest.raises(RuntimeError, match="boom"):
        resume_module.deliver(session.id)

    assert _session_rows(db, session) == []
    db.refresh(monitor_a)
    assert monitor_a.delivered_message_id is None
    assert jobs_module.open_job(db, "delivery", session.id) is not None


async def test_a_delivered_monitor_leaves_the_active_list(
    app: FastAPI, db: Session
) -> None:
    session, _, _, _, _ = _settled_pair(db)
    await evaluate_monitors(MemorySessionLog())
    assert len(monitors_module.active_monitors(db, [session.id])[session.id]) == 2

    drain_jobs(kinds=("delivery",))

    assert monitors_module.active_monitors(db, [session.id]) == {}


async def test_a_plain_delivery_notes_every_pending_wake_in_order(
    app: FastAPI, db: Session
) -> None:
    session, run_a, run_b, monitor_a, monitor_b = _settled_pair(db)
    await evaluate_monitors(MemorySessionLog())

    event_id, _reply_id = resume_module.deliver(session.id)

    event = db.get(AgentMessage, event_id)
    assert event is not None
    db.refresh(monitor_a)
    db.refresh(monitor_b)
    notes = [outcomes_module.outcome_text(db, m) for m in (monitor_a, monitor_b)]
    assert event.parts["parts"] == [
        {"type": "text", "text": "\n\n".join(notes)},
        {"type": "run-ref", "run_id": str(run_a.id), "name": monitor_a.name},
        {"type": "run-ref", "run_id": str(run_b.id), "name": monitor_b.name},
    ]


async def test_a_delivery_skips_a_wake_another_writer_stamped_after_its_read(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, run_a, run_b, monitor_a, monitor_b = _settled_pair(db)
    await evaluate_monitors(MemorySessionLog())
    stamps = _stamp_after_read(monkeypatch, settled=[monitor_a])

    delivered = resume_module.deliver(session.id)

    assert len(delivered) == 2
    event = db.get(AgentMessage, delivered[0])
    assert event is not None
    text = _event_text(event)
    assert str(run_a.id) not in text
    assert f"Run {run_b.id} finished with status FAILED" in text
    refs = [p for p in event.parts["parts"] if p["type"] != "text"]
    assert [p["run_id"] for p in refs] == [str(run_b.id)]
    db.refresh(monitor_a)
    db.refresh(monitor_b)
    assert monitor_a.delivered_message_id == stamps[0]
    assert monitor_b.delivered_message_id == event.id


async def test_a_delivery_that_wins_no_wake_only_closes_its_job(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, _, _, monitor_a, monitor_b = _settled_pair(db)
    await evaluate_monitors(MemorySessionLog())
    _stamp_after_read(monkeypatch, settled=[monitor_a, monitor_b])

    assert resume_module.deliver(session.id) == []

    assert _session_rows(db, session) == []
    assert jobs_module.open_job(db, "delivery", session.id) is None
    assert (
        db.scalar(select(func.count()).select_from(Job).where(Job.kind == "turn")) == 0
    )


async def test_a_delivery_skips_an_early_wake_another_writer_stamped_after_its_read(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    running = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    running.agent_session_id = session.id
    db.commit()
    early = arm_run(db, session, running)
    fail_job(db, running)
    done = add_run(db, project=project, status=RunStatus.COMPLETED)
    arm_run(db, session, done)
    await evaluate_monitors(MemorySessionLog())
    _stamp_after_read(monkeypatch, early=[early])

    event_id, _reply_id = resume_module.deliver(session.id)

    event = db.get(AgentMessage, event_id)
    assert event is not None
    text = _event_text(event)
    assert "a job failed" not in text
    assert f"Run {done.id} finished with status COMPLETED" in text


# --- monitor_context ----------------------------------------------------------


async def test_the_fold_leaves_armed_rows_armed_and_stamps_a_cleared_note(
    app: FastAPI, db: Session
) -> None:
    _make_ready(db)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    running = add_run(db, project=project, status=RunStatus.RUNNING)
    armed = arm_run(db, session, running)
    cleared = arm_run(
        db, session, add_run(db, project=project, status=RunStatus.CANCELLED)
    )
    await evaluate_monitors(MemorySessionLog())
    db.refresh(cleared)
    assert cleared.state == MonitorState.CLEARED

    opened = open_interactive(db, session, "hi")

    assert [m["id"] for m in opened.monitors["armed"]] == [str(armed.id)]
    assert opened.monitors["notes"] == [outcomes_module.outcome_text(db, cleared)]
    assert "cleared: CANCELLED" in opened.monitors["notes"][0]
    db.refresh(armed)
    db.refresh(cleared)
    assert armed.state == MonitorState.ARMED
    assert armed.delivered_message_id is None
    assert cleared.delivered_message_id is not None

    _complete_open_rows(db, session)
    again = open_interactive(db, session, "and now?")
    assert again.monitors["notes"] == []
    assert again.monitors["armed"] == opened.monitors["armed"]


async def test_the_fold_says_deleted_for_a_run_that_is_gone(
    app: FastAPI, db: Session
) -> None:
    _make_ready(db)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    monitor = arm_monitor(
        db,
        session=session,
        kind=monitors_module.MonitorKind.RUN,
        subject_id=uuid.uuid4(),
        name="gone",
        message="watching",
    )
    await evaluate_monitors(MemorySessionLog())
    db.refresh(monitor)
    assert monitor.outcome == {"status": "deleted"}

    opened = open_interactive(db, session, "hi")

    assert "deleted" in opened.monitors["notes"][0]
    assert "cancelled" not in opened.monitors["notes"][0]


async def test_a_fired_row_folded_first_is_not_delivered_again(
    app: FastAPI, db: Session
) -> None:
    _make_ready(db)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    monitor = arm_run(db, session, add_run(db, project=project))
    await evaluate_monitors(MemorySessionLog())

    opened = open_interactive(db, session, "hi")

    assert len(opened.monitors["notes"]) == 1
    db.refresh(monitor)
    assert monitor.delivered_message_id is not None
    _complete_open_rows(db, session)
    assert drain_jobs(kinds=("delivery",)) == 1
    assert [m.role for m in _session_rows(db, session)] == ["user", "assistant"]


async def test_the_fold_notes_an_early_wake_and_stamps_it(
    app: FastAPI, db: Session
) -> None:
    _make_ready(db)
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(db, project=project, status=RunStatus.RUNNING, exit_code=None)
    monitor = arm_run(db, session, run)
    fail_job(db, run)
    await evaluate_monitors(MemorySessionLog())

    opened = open_interactive(db, session, "hi")

    assert "a job failed" in opened.monitors["notes"][0]
    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED
    assert monitor.early_delivered_message_id is not None
    assert monitor.delivered_message_id is None


def test_the_fold_does_not_commit_and_skips_a_row_stamped_first(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, _, _, monitor_a, monitor_b = _settled_pair(db)
    for monitor in (monitor_a, monitor_b):
        monitor.state = MonitorState.FIRED
        monitor.settled_at = utcnow()
    db.commit()
    _stamp_after_read(monkeypatch, settled=[monitor_a])
    prompt_id = uuid.uuid4()

    context = resume_module.monitor_context(db, session, delivered_message_id=prompt_id)

    assert len(context["notes"]) == 1
    assert str(monitor_b.subject_id) in context["notes"][0]
    db.rollback()
    db.refresh(monitor_b)
    assert monitor_b.delivered_message_id is None


# --- end to end ---------------------------------------------------------------


def _bundle_sessions(
    db: Session, tmp_path: Path, status: RunStatus, *, watchers: int = 2
) -> tuple[Run, list[AgentSession], list[AgentMonitor]]:
    user = db.scalar(select(User).where(User.username == "system"))
    project = registered_project(db, user, local_git_repo(tmp_path))
    sessions = []
    for _ in range(watchers):
        session = AgentSession(user_id=user.id, project_id=project.id)
        db.add(session)
        sessions.append(session)
    db.commit()
    run = study_run(db, study=study_for(db, sessions[0]), status=status)
    monitors = [arm_run(db, session, run) for session in sessions]
    return run, sessions, monitors


async def test_a_settled_bundle_run_wakes_each_watching_session_exactly_once(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    run, sessions, monitors = _bundle_sessions(db, tmp_path, RunStatus.RUNNING)
    transition(db, run.id, RunStatus.COMPLETED, exit_code=0)
    db.commit()

    # Terminal but unsettled, so the monitors wait for the verdict row.
    await evaluate_monitors(MemorySessionLog())
    assert (
        db.scalar(select(func.count()).select_from(Job).where(Job.kind == "delivery"))
        == 0
    )

    assert drain_jobs(kinds=("settle",)) == 1
    db.expire_all()
    assert db.get(StudyRun, run.id).verdict is not None

    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 2

    for session, monitor in zip(sessions, monitors, strict=True):
        event, reply = _session_rows(db, session)
        assert (event.role, reply.role, reply.status) == (
            "event",
            "assistant",
            "queued",
        )
        assert _event_text(event).startswith("Bundle verdict:")
        db.refresh(monitor)
        assert monitor.state == MonitorState.FIRED
        assert monitor.delivered_message_id == event.id

    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 0
    assert drain_jobs(kinds=("settle",)) == 0
    for session in sessions:
        assert len(_session_rows(db, session)) == 2


async def test_a_bundle_monitor_past_its_deadline_waits_for_the_verdict_row(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    run, _sessions, (monitor, _) = _bundle_sessions(db, tmp_path, RunStatus.RUNNING)
    monitor.deadline = utcnow() - timedelta(minutes=1)
    transition(db, run.id, RunStatus.COMPLETED, exit_code=0)
    db.commit()

    await evaluate_monitors(MemorySessionLog())
    db.refresh(monitor)
    assert monitor.state == MonitorState.ARMED

    assert drain_jobs(kinds=("settle",)) == 1
    await evaluate_monitors(MemorySessionLog())
    db.refresh(monitor)
    assert monitor.state == MonitorState.FIRED


async def test_a_bundle_monitor_settled_under_a_queued_prompt_is_folded(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    _make_ready(db)
    run, sessions, (monitor, _) = _bundle_sessions(db, tmp_path, RunStatus.RUNNING)
    session = sessions[0]
    reply_id = uuid.uuid4()
    open_interactive_turn(db, session, "hi", reply_id)
    transition(db, run.id, RunStatus.COMPLETED, exit_code=0)
    db.commit()
    drain_jobs(kinds=("settle",))

    await evaluate_monitors(MemorySessionLog())
    drain_jobs(kinds=("delivery",))

    assert [m.role for m in _session_rows(db, session)] == ["user", "assistant"]
    assert jobs_module.open_job(db, "delivery", session.id) is None
    opened = opened_turn(db, reply_id)
    assert opened.monitors["notes"][0].startswith("Bundle verdict:")
    db.refresh(monitor)
    assert monitor.delivered_message_id is not None


async def test_a_bundle_run_swept_failed_gets_a_status_row_and_one_delivery(
    app: FastAPI, db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, sessions, _ = _bundle_sessions(db, tmp_path, RunStatus.RUNNING, watchers=1)
    run.started_at = utcnow() - timedelta(hours=2)
    db.commit()
    settings_override(mode="server", run_max_duration=60)

    async def _stop(_run_id: uuid.UUID) -> None:
        return None

    monkeypatch.setattr(reconcile, "stop_job", _stop)

    await reconcile.sweep_stuck_runs()
    db.expire_all()
    assert db.get(Run, run.id).status == RunStatus.FAILED

    assert drain_jobs(kinds=("settle",)) == 1
    row = db.get(StudyRun, run.id)
    assert row is not None
    assert row.verdict == "fail"
    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 1
    await evaluate_monitors(MemorySessionLog())
    assert drain_jobs(kinds=("delivery",)) == 0

    (event, _reply) = _session_rows(db, sessions[0])
    assert "finished with status FAILED" in _event_text(event)
    assert _event_text(event).startswith("Bundle verdict: fail")


# --- run_delivery: the log ----------------------------------------------------


class _Job:
    def __init__(self, ref_id: uuid.UUID) -> None:
        self.ref_id = ref_id


async def test_run_delivery_publishes_the_event_the_reply_then_the_monitors(
    app: FastAPI, db: Session
) -> None:
    session, _, _, _, _ = _settled_pair(db)
    await evaluate_monitors(MemorySessionLog())
    log = MemorySessionLog()

    await run_delivery(
        _Job(session.id), JobSignals(asyncio.Event(), asyncio.Event()), log=log
    )

    frames = await session_frames(log, session.id)
    assert [f.event for f in frames] == ["message", "message", "monitors"]
    event, reply = _session_rows(db, session)
    assert json.loads(frames[0].data)["message"]["id"] == str(event.id)
    assert json.loads(frames[1].data)["message"]["id"] == str(reply.id)
    assert json.loads(frames[2].data)["monitors"] == []


async def test_a_deferred_delivery_publishes_nothing(app: FastAPI, db: Session) -> None:
    session, _, _, _, _ = _settled_pair(db)
    await evaluate_monitors(MemorySessionLog())
    db.add(
        AgentMessage(
            session_id=session.id, role="assistant", parts={}, status="streaming"
        )
    )
    db.commit()
    log = MemorySessionLog()

    await run_delivery(
        _Job(session.id), JobSignals(asyncio.Event(), asyncio.Event()), log=log
    )

    assert await session_frames(log, session.id) == []


async def test_a_gone_session_publishes_nothing(app: FastAPI, db: Session) -> None:
    gone = uuid.uuid4()
    log = MemorySessionLog()

    await run_delivery(
        _Job(gone), JobSignals(asyncio.Event(), asyncio.Event()), log=log
    )

    assert await session_frames(log, gone) == []
