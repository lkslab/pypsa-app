"""`run_turn` as the worker's `turn` runner: a fakellm turn from a queued row to a
settled one, and every way the job can be told to stop."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend import jobs
from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.agent import turn_job
from pypsa_app.backend.agent.deps import JobSignals
from pypsa_app.backend.agent.turn_job import run_turn
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    Job,
    MessageStatus,
    User,
    UserStatus,
)
from pypsa_app.backend.services.agent.status import settle_message
from pypsa_app.backend.services.agent.turn_log import LogFrame, MemoryTurnLog
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from pypsa_app.worker import loop
from runner.percall.runtime import DisabledRuntime
from tests.helpers.agent import enqueue_turn
from tests.helpers.agent_monitors import add_session
from tests.helpers.fakellm_server import make_fakellm_ready
from tests.helpers.users import add_project, add_user
from tests.helpers.waiting import async_wait_for
from tests.helpers.worker import serving_worker

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from sqlalchemy.orm import Session

WAIT = 15.0


@pytest.fixture
def ready(
    engine_db: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fakellm_server: str,
) -> Session:
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))
    make_fakellm_ready(monkeypatch, fakellm_server)
    return engine_db


@pytest.fixture
def log() -> MemoryTurnLog:
    return MemoryTurnLog()


def _worker(log: MemoryTurnLog) -> Any:
    return serving_worker(
        kinds=frozenset({"turn"}),
        log=log,
        runtime=DisabledRuntime(),
        registry=BackendRegistry(),
    )


def _enqueue(db: Session, prompt: str, *, user: User | None = None) -> AgentMessage:
    user = user or add_user(db)
    session = add_session(db, user, add_project(db, user))
    return enqueue_turn(db, session, prompt)


def _row(message_id: uuid.UUID) -> AgentMessage:
    with new_session() as db:
        row = db.get(AgentMessage, message_id)
        assert row is not None
        db.expunge(row)
        return row


def _job_done(message_id: uuid.UUID) -> bool:
    with new_session() as db:
        job = db.query(Job).filter_by(kind="turn", ref_id=message_id).one()
        return job.done_at is not None


async def _settled(message_id: uuid.UUID) -> AgentMessage:
    return await async_wait_for(
        lambda: (
            row
            if (row := _row(message_id)).status
            not in (MessageStatus.QUEUED, MessageStatus.STREAMING)
            else None
        ),
        timeout=WAIT,
        interval=0.05,
        message="the turn never settled",
    )


async def _streaming_text(log: MemoryTurnLog, message_id: uuid.UUID) -> None:
    """Wait until the turn's first text reached the log, so it is mid-stream."""

    async def seen() -> list[LogFrame] | None:
        entries = await log.read_after(message_id, 0)
        return entries if any(e.event == "text-delta" for e in entries) else None

    deadline = asyncio.get_running_loop().time() + WAIT
    while await seen() is None:
        assert asyncio.get_running_loop().time() < deadline, "no text streamed"
        await asyncio.sleep(0.05)


def _text(row: AgentMessage) -> str:
    return "".join(p["text"] for p in row.parts["parts"] if p["type"] == "text")


async def test_a_turn_completes_with_parts_usage_history_and_done(
    ready: Session, log: MemoryTurnLog
) -> None:
    reply = _enqueue(ready, "hello")

    async with _worker(log):
        row = await _settled(reply.id)

    assert row.status == MessageStatus.COMPLETE
    assert _text(row) == "ok"
    assert row.model_messages
    assert row.input_tokens is not None
    assert row.output_tokens is not None
    assert _job_done(reply.id)
    events = [e.event for e in await log.read_after(reply.id, 0)]
    assert "text-delta" in events
    assert events[-1] == "done"


async def test_cancel_stops_a_streaming_turn_and_keeps_its_parts(
    ready: Session, log: MemoryTurnLog
) -> None:
    reply = _enqueue(ready, "!hold 30")

    async with _worker(log):
        await _streaming_text(log, reply.id)
        with new_session() as db:
            jobs.request_cancel(db, "turn", reply.id)
            db.commit()
        row = await _settled(reply.id)

    assert row.status == MessageStatus.CANCELLED
    assert _text(row) == "he"
    assert _job_done(reply.id)
    frames = await log.read_after(reply.id, 0)
    assert [f.event for f in frames if f.event == "failure"] == []
    assert frames[-1].event == "done"
    assert json.loads(frames[-1].data) == {"event": "done", "outcome": "cancelled"}


async def test_a_stopping_worker_lets_a_short_turn_finish_within_the_grace(
    ready: Session, log: MemoryTurnLog
) -> None:
    reply = _enqueue(ready, "!hold 1")

    async with _worker(log) as worker:
        await _streaming_text(log, reply.id)
        worker.request_stop()
        row = await _settled(reply.id)

    assert row.status == MessageStatus.COMPLETE
    assert _text(row) == "held"
    assert _job_done(reply.id)
    # The optional extras are skipped once the worker is draining.
    assert "title" not in [e.event for e in await log.read_after(reply.id, 0)]


async def test_a_stopping_worker_interrupts_a_long_turn_after_the_grace(
    ready: Session, log: MemoryTurnLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(loop, "TURN_STOP_GRACE", 0.3)
    reply = _enqueue(ready, "!hold 30")

    async with _worker(log) as worker:
        await _streaming_text(log, reply.id)
        worker.request_stop()
        row = await _settled(reply.id)

    assert row.status == MessageStatus.INTERRUPTED
    assert _text(row) == "he"
    assert _job_done(reply.id)


async def test_a_drain_during_the_extras_ends_them_and_completes_the_turn(
    ready: Session, log: MemoryTurnLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(loop, "TURN_STOP_GRACE", 0.5)
    titling = asyncio.Event()

    async def hung_title(*_args: Any, **_kwargs: Any) -> None:
        titling.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(turn_job, "title_turn", hung_title)
    reply = _enqueue(ready, "What is the peak load?")

    async with _worker(log) as worker:
        await asyncio.wait_for(titling.wait(), WAIT)
        worker.request_stop()
        row = await _settled(reply.id)

    assert row.status == MessageStatus.COMPLETE
    assert _text(row) == "ok"
    assert _job_done(reply.id)
    events = [e.event for e in await log.read_after(reply.id, 0)]
    assert "title" not in events
    assert events[-1] == "done"


async def test_a_cancel_during_the_extras_keeps_the_turn_complete(
    ready: Session, log: MemoryTurnLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    titling = asyncio.Event()

    async def hung_title(*_args: Any, **_kwargs: Any) -> None:
        titling.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(turn_job, "title_turn", hung_title)
    reply = _enqueue(ready, "What is the peak load?")

    async with _worker(log):
        await asyncio.wait_for(titling.wait(), WAIT)
        with new_session() as db:
            jobs.request_cancel(db, "turn", reply.id)
            db.commit()
        row = await _settled(reply.id)

    assert row.status == MessageStatus.COMPLETE
    assert _text(row) == "ok"
    events = await log.read_after(reply.id, 0)
    assert "failure" not in [e.event for e in events]
    assert json.loads(events[-1].data)["outcome"] == "complete"


async def test_a_title_error_is_logged_and_the_turn_stays_complete(
    ready: Session,
    log: MemoryTurnLog,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def broken_title(*_args: Any, **_kwargs: Any) -> None:
        msg = "title boom"
        raise RuntimeError(msg)

    monkeypatch.setattr(turn_job, "title_turn", broken_title)
    reply = _enqueue(ready, "What is the peak load?")

    async with _worker(log):
        row = await _settled(reply.id)

    assert row.status == MessageStatus.COMPLETE
    assert any(
        r.exc_info and "title boom" in str(r.exc_info[1]) for r in caplog.records
    )


async def test_a_turn_past_its_timeout_ends_in_error_with_the_timeout_event(
    ready: Session, log: MemoryTurnLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings_module.settings, "agent_turn_timeout", 1)
    reply = _enqueue(ready, "!hold 30")

    async with _worker(log):
        row = await _settled(reply.id)

    assert row.status == MessageStatus.ERROR
    assert _text(row) == "he"
    frames = await log.read_after(reply.id, 0)
    failures = [json.loads(f.data) for f in frames if f.event == "failure"]
    assert [f["kind"] for f in failures] == ["timeout"]
    assert [f.event for f in frames][-2:] == ["failure", "done"]
    assert json.loads(frames[-1].data)["outcome"] == "error"
    assert _job_done(reply.id)


async def test_a_disabled_user_is_refused_at_claim(
    ready: Session, log: MemoryTurnLog
) -> None:
    user = add_user(ready)
    reply = _enqueue(ready, "hi", user=user)
    user.status = UserStatus.DISABLED
    ready.commit()

    async with _worker(log):
        row = await _settled(reply.id)

    assert row.status == MessageStatus.ERROR
    assert _job_done(reply.id)
    entries = await log.read_after(reply.id, 0)
    assert [e.event for e in entries] == ["failure", "done"]
    assert json.loads(entries[0].data) == {
        "event": "failure",
        "kind": "refused",
        "message": "Your account is disabled",
        "status": None,
    }
    assert json.loads(entries[1].data) == {"event": "done", "outcome": "error"}


async def test_a_reclaimed_streaming_row_is_interrupted_without_rerunning(
    ready: Session, log: MemoryTurnLog
) -> None:
    reply = _enqueue(ready, "hi")
    with new_session() as db:
        row = db.get(AgentMessage, reply.id)
        assert row is not None
        row.status = MessageStatus.STREAMING
        row.parts = {"version": 1, "parts": [{"type": "text", "text": "partial"}]}
        db.commit()

    async with _worker(log):
        row = await _settled(reply.id)

    assert row.status == MessageStatus.INTERRUPTED
    assert _text(row) == "partial"
    assert _job_done(reply.id)
    assert await log.read_after(reply.id, 0) == []


async def test_a_turn_whose_row_was_settled_elsewhere_stops_without_a_final_write(
    ready: Session, log: MemoryTurnLog
) -> None:
    reply = _enqueue(ready, "!hold 1")

    async with _worker(log) as worker:
        await _streaming_text(log, reply.id)
        with new_session() as db:
            assert settle_message(db, reply.id, MessageStatus.CANCELLED)
            db.commit()
        await async_wait_for(
            lambda: True if worker.held["turn"] == 0 else None,
            timeout=WAIT,
            interval=0.05,
            message="the turn kept running on a settled row",
        )

    row = _row(reply.id)
    assert row.status == MessageStatus.CANCELLED
    assert "done" not in [e.event for e in await log.read_after(reply.id, 0)]


async def test_a_completed_first_turn_titles_its_session(
    ready: Session, log: MemoryTurnLog
) -> None:
    reply = _enqueue(ready, "What is the peak load?")

    async with _worker(log):
        await _settled(reply.id)

    with new_session() as db:
        session = db.get(AgentSession, _row(reply.id).session_id)
        assert session is not None
        assert session.name == "ok"
    assert "title" in [e.event for e in await log.read_after(reply.id, 0)]


async def test_a_cancelled_turn_proposes_no_title(
    ready: Session, log: MemoryTurnLog
) -> None:
    reply = _enqueue(ready, "!hold 30")

    async with _worker(log):
        await _streaming_text(log, reply.id)
        with new_session() as db:
            jobs.request_cancel(db, "turn", reply.id)
            db.commit()
        await _settled(reply.id)

    assert "title" not in [e.event for e in await log.read_after(reply.id, 0)]


async def test_a_drain_past_the_grace_interrupts_the_turn_and_propagates(
    ready: Session, log: MemoryTurnLog
) -> None:
    reply = _enqueue(ready, "!hold 30")
    signals = JobSignals(cancel=asyncio.Event(), stop=asyncio.Event())
    runner = asyncio.create_task(
        run_turn(
            SimpleNamespace(ref_id=reply.id),
            signals,
            log=log,
            runtime=DisabledRuntime(),
            registry=BackendRegistry(),
        )
    )
    await _streaming_text(log, reply.id)

    signals.stop.set()
    await asyncio.sleep(0.2)
    assert not runner.done()
    runner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await runner

    row = _row(reply.id)
    assert row.status == MessageStatus.INTERRUPTED
    assert _text(row) == "he"
    assert _job_done(reply.id)
