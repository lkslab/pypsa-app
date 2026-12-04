"""`run_turn` as the worker's `turn` runner: a fakellm turn from a queued row to a
settled one, and every way the job can be told to stop."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend import jobs
from pypsa_app.backend.agent import turn_job
from pypsa_app.backend.database import new_session
from pypsa_app.backend.inloop import JobSignals
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    Job,
    MessageStatus,
    User,
    UserStatus,
)
from pypsa_app.backend.services.agent.session_log import MemorySessionLog
from pypsa_app.backend.services.agent.status import settle_message
from pypsa_app.worker.jobs.turn import run_turn
from tests.support.agent import enqueue_turn, session_frames
from tests.support.agent_monitors import add_session
from tests.support.fakes.fakellm_endpoint import make_fakellm_ready
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user
from tests.support.waiting import async_wait_for
from tests.support.worker import serving_worker

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from sqlalchemy.orm import Session

WAIT = 15.0


@pytest.fixture
def ready(
    engine_db: Session,
    tmp_path: Path,
    fakellm_server: str,
) -> Session:
    settings_override(data_dir=str(tmp_path))
    make_fakellm_ready(fakellm_server)
    return engine_db


@pytest.fixture
def log() -> MemorySessionLog:
    return MemorySessionLog()


def _worker(log: MemorySessionLog, turn_stop_grace: float | None = None) -> Any:
    return serving_worker(
        turn_stop_grace=turn_stop_grace,
        kinds=frozenset({"turn"}),
        log=log,
        exec=None,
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


async def _frames(log: MemorySessionLog, reply: AgentMessage) -> list[dict[str, Any]]:
    """The session's frames, decoded, in log order."""
    return [json.loads(f.data) for f in await session_frames(log, reply.session_id)]


async def _events(log: MemorySessionLog, reply: AgentMessage) -> list[str]:
    return [f["event"] for f in await _frames(log, reply)]


async def _streaming_text(log: MemorySessionLog, reply: AgentMessage) -> None:
    """Wait until the turn's first text reached the log, so it is mid-stream."""

    async def streamed() -> bool | None:
        return "text-delta" in await _events(log, reply) or None

    await async_wait_for(
        streamed, timeout=WAIT, interval=0.05, message="no text streamed"
    )


def _text(row: AgentMessage) -> str:
    return "".join(p["text"] for p in row.parts["parts"] if p["type"] == "text")


async def test_a_turn_completes_with_parts_usage_history_and_a_settled_frame(
    ready: Session, log: MemorySessionLog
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
    frames = await _frames(log, reply)
    assert "text-delta" in [f["event"] for f in frames]
    assert frames[-1]["event"] == "message"
    assert frames[-1]["message"]["id"] == str(reply.id)
    assert frames[-1]["message"]["status"] == "complete"
    assert frames[-1]["message"]["failure"] is None


async def test_a_claim_publishes_the_streaming_row_then_the_monitors(
    ready: Session, log: MemorySessionLog
) -> None:
    reply = _enqueue(ready, "!hold 30")

    async with _worker(log):
        await _streaming_text(log, reply)
        frames = await _frames(log, reply)

    assert [f["event"] for f in frames[:2]] == ["message", "monitors"]
    assert frames[0]["message"]["status"] == "streaming"


async def test_a_provider_failure_settles_error_with_the_failure_on_row_and_frame(
    ready: Session, log: MemorySessionLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(*_args: Any, **_kwargs: Any) -> Any:
        msg = "provider boom"
        raise RuntimeError(msg)
        yield

    monkeypatch.setattr(turn_job, "turn_events", broken)
    reply = _enqueue(ready, "hello")

    async with _worker(log):
        row = await _settled(reply.id)

    assert row.status == MessageStatus.ERROR
    assert row.failure is not None
    assert row.failure["kind"] == "provider"
    last = (await _frames(log, reply))[-1]
    assert last["event"] == "message"
    assert last["message"]["failure"]["kind"] == "provider"


async def test_a_turn_restores_eagerly_and_fails_with_its_own_kind_when_it_cannot(
    ready: Session, log: MemorySessionLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Eager, so outputs past the lazy threshold are real files in the sandbox."""
    calls: list[dict[str, Any]] = []

    def broken(_id: Any, **kwargs: Any) -> None:
        calls.append(kwargs)
        msg = "restore boom"
        raise RuntimeError(msg)

    monkeypatch.setattr(turn_job, "ensure_current", broken)
    reply = _enqueue(ready, "hello")

    async with _worker(log):
        row = await _settled(reply.id)

    assert calls == [{"eager": True}]
    assert row.status == MessageStatus.ERROR
    assert row.failure is not None
    assert row.failure["kind"] == "workdir"


async def test_cancel_stops_a_streaming_turn_and_keeps_its_parts(
    ready: Session, log: MemorySessionLog
) -> None:
    reply = _enqueue(ready, "!hold 30")

    async with _worker(log):
        await _streaming_text(log, reply)
        with new_session() as db:
            jobs.request_cancel(db, "turn", reply.id)
            db.commit()
        row = await _settled(reply.id)

    assert row.status == MessageStatus.CANCELLED
    assert _text(row) == "he"
    assert _job_done(reply.id)
    last = (await _frames(log, reply))[-1]
    assert last["event"] == "message"
    assert last["message"]["status"] == "cancelled"
    assert last["message"]["failure"] is None


async def test_a_stopping_worker_lets_a_short_turn_finish_within_the_grace(
    ready: Session, log: MemorySessionLog
) -> None:
    reply = _enqueue(ready, "!hold 1")

    async with _worker(log) as worker:
        await _streaming_text(log, reply)
        worker.request_stop()
        row = await _settled(reply.id)

    assert row.status == MessageStatus.COMPLETE
    assert _text(row) == "held"
    assert _job_done(reply.id)
    # The optional extras are skipped once the worker is draining.
    assert "session" not in await _events(log, reply)


async def test_a_stopping_worker_interrupts_a_long_turn_after_the_grace(
    ready: Session, log: MemorySessionLog
) -> None:
    reply = _enqueue(ready, "!hold 30")

    async with _worker(log, turn_stop_grace=0.3) as worker:
        await _streaming_text(log, reply)
        worker.request_stop()
        row = await _settled(reply.id)

    assert row.status == MessageStatus.INTERRUPTED
    assert _text(row) == "he"
    assert _job_done(reply.id)


async def test_a_drain_during_the_extras_ends_them_and_completes_the_turn(
    ready: Session, log: MemorySessionLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    titling = asyncio.Event()

    async def hung_title(*_args: Any, **_kwargs: Any) -> None:
        titling.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(turn_job, "title_turn", hung_title)
    reply = _enqueue(ready, "What is the peak load?")

    async with _worker(log, turn_stop_grace=0.5) as worker:
        await asyncio.wait_for(titling.wait(), WAIT)
        worker.request_stop()
        row = await _settled(reply.id)

    assert row.status == MessageStatus.COMPLETE
    assert _text(row) == "ok"
    assert _job_done(reply.id)
    frames = await _frames(log, reply)
    assert "session" not in [f["event"] for f in frames]
    assert frames[-1]["message"]["status"] == "complete"


async def test_a_cancel_during_the_extras_keeps_the_turn_complete(
    ready: Session, log: MemorySessionLog, monkeypatch: pytest.MonkeyPatch
) -> None:
    titling = asyncio.Event()

    async def hung_title(*_args: Any, **_kwargs: Any) -> None:
        titling.set()
        await asyncio.Event().wait()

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
    last = (await _frames(log, reply))[-1]
    assert last["message"]["status"] == "complete"
    assert last["message"]["failure"] is None


async def test_a_title_error_is_logged_and_the_turn_stays_complete(
    ready: Session,
    log: MemorySessionLog,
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


async def test_a_turn_past_its_timeout_ends_in_error_with_the_timeout_failure(
    ready: Session, log: MemorySessionLog
) -> None:
    settings_override(mode="server", agent_turn_timeout=1)
    reply = _enqueue(ready, "!hold 30")

    async with _worker(log):
        row = await _settled(reply.id)

    assert row.status == MessageStatus.ERROR
    assert _text(row) == "he"
    assert row.failure is not None
    assert row.failure["kind"] == "timeout"
    last = (await _frames(log, reply))[-1]
    assert last["message"]["status"] == "error"
    assert last["message"]["failure"]["kind"] == "timeout"
    assert _job_done(reply.id)


async def test_a_disabled_user_is_refused_at_claim(
    ready: Session, log: MemorySessionLog
) -> None:
    user = add_user(ready)
    reply = _enqueue(ready, "hi", user=user)
    user.status = UserStatus.DISABLED
    ready.commit()

    async with _worker(log):
        row = await _settled(reply.id)

    assert row.status == MessageStatus.ERROR
    assert _job_done(reply.id)
    assert row.failure == {
        "kind": "refused",
        "message": "Your account is disabled",
        "status": None,
    }
    frames = await _frames(log, reply)
    assert [f["event"] for f in frames] == ["message", "monitors"]
    assert frames[0]["message"]["status"] == "error"
    assert frames[0]["message"]["failure"]["kind"] == "refused"


async def test_a_reclaimed_streaming_row_is_interrupted_without_rerunning(
    ready: Session, log: MemorySessionLog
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
    assert await session_frames(log, reply.session_id) == []


async def test_a_turn_whose_row_was_settled_elsewhere_stops_without_a_final_write(
    ready: Session, log: MemorySessionLog
) -> None:
    reply = _enqueue(ready, "!hold 1")

    async with _worker(log) as worker:
        await _streaming_text(log, reply)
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
    settled = [
        f["message"]["status"]
        for f in await _frames(log, reply)
        if f["event"] == "message"
    ]
    assert settled == ["streaming"]


async def test_a_completed_first_turn_titles_its_session(
    ready: Session, log: MemorySessionLog
) -> None:
    reply = _enqueue(ready, "What is the peak load?")

    async with _worker(log):
        await _settled(reply.id)

    with new_session() as db:
        session = db.get(AgentSession, _row(reply.id).session_id)
        assert session is not None
        assert session.name == "ok"
    assert "session" in await _events(log, reply)


async def test_a_cancelled_turn_proposes_no_title(
    ready: Session, log: MemorySessionLog
) -> None:
    reply = _enqueue(ready, "!hold 30")

    async with _worker(log):
        await _streaming_text(log, reply)
        with new_session() as db:
            jobs.request_cancel(db, "turn", reply.id)
            db.commit()
        await _settled(reply.id)

    assert "session" not in await _events(log, reply)


async def test_a_drain_past_the_grace_interrupts_the_turn_and_propagates(
    ready: Session, log: MemorySessionLog
) -> None:
    reply = _enqueue(ready, "!hold 30")
    signals = JobSignals(cancel=asyncio.Event(), stop=asyncio.Event())
    runner = asyncio.create_task(
        run_turn(
            SimpleNamespace(ref_id=reply.id),
            signals,
            log=log,
            exec=None,
        )
    )
    await _streaming_text(log, reply)

    signals.stop.set()
    # The grace is not over: the turn keeps running for as long as we look.
    done, _pending = await asyncio.wait({runner}, timeout=0.2)
    assert not done
    runner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await runner

    row = _row(reply.id)
    assert row.status == MessageStatus.INTERRUPTED
    assert _text(row) == "he"
    assert _job_done(reply.id)
