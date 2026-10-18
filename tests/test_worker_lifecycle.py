"""The worker's lifecycle with turns in flight, driven over the api routes: drain, kill,
api restart and two replicas, each asserting the row, its kept parts and the job."""

from __future__ import annotations

import asyncio
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING
from unittest import mock

import pytest
from fastapi import FastAPI

from pypsa_app.backend import jobs
from pypsa_app.backend.agent.runners import agent_runners
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.liveness import as_instance
from pypsa_app.backend.models import AgentMessage, Job, MessageStatus
from pypsa_app.backend.services.agent import llm, status
from pypsa_app.backend.services.agent.status import OPEN_STATUSES, reap_stale_turns
from pypsa_app.backend.services.agent.turn_log import MemoryTurnLog
from pypsa_app.backend.services.agent.turn_sink import TurnSink
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from pypsa_app.worker import loop
from pypsa_app.worker.loop import Worker
from runner.percall.runtime import DisabledRuntime
from tests.helpers.fakellm_server import make_fakellm_ready
from tests.helpers.turn_api import (
    AGENT_PREFIX,
    WAIT,
    Tail,
    new_chat_session,
    post_message,
    read_events,
    status_of,
    viewer,
)
from tests.helpers.users import admin_user, authenticate_as
from tests.helpers.waiting import async_wait_for
from tests.helpers.worker import INLOOP_HEARTBEAT, serving_worker

if TYPE_CHECKING:
    from pypsa_app.backend.settings import JobKind


@pytest.fixture(autouse=True)
def _isolate_discovery() -> None:
    llm._discovery_cache.clear()


@pytest.fixture
def replicas(
    app_factory, monkeypatch: pytest.MonkeyPatch, fakellm_server: str
) -> tuple[FastAPI, FastAPI]:
    """Two api replicas on one database and one turn log."""
    a = app_factory((agent_router, AGENT_PREFIX))
    make_fakellm_ready(monkeypatch, fakellm_server)
    a.state.turn_log = MemoryTurnLog()
    b = FastAPI()
    install_exception_handlers(b)
    b.include_router(agent_router, prefix=AGENT_PREFIX)
    b.state.backend_registry = BackendRegistry()
    b.state.turn_log = a.state.turn_log
    with new_session() as db:
        user = admin_user(db)
    for app in (a, b):
        authenticate_as(app, user)
    return a, b


def _turn_worker(app: FastAPI, kinds: frozenset[JobKind] = frozenset({"turn"})):
    return serving_worker(
        kinds=kinds,
        log=app.state.turn_log,
        runtime=DisabledRuntime(),
        registry=BackendRegistry(),
    )


def _row(message_id: uuid.UUID) -> AgentMessage:
    with new_session() as db:
        row = db.get(AgentMessage, message_id)
        assert row is not None
        db.expunge(row)
        return row


def _text(row: AgentMessage) -> str:
    return "".join(p["text"] for p in row.parts["parts"] if p["type"] == "text")


def _done_at(kind: JobKind, ref_id: uuid.UUID):
    with new_session() as db:
        return db.query(Job).filter_by(kind=kind, ref_id=ref_id).one().done_at


async def _settled(message_id: uuid.UUID) -> AgentMessage:
    await async_wait_for(
        lambda: True if status_of(message_id) not in OPEN_STATUSES else None,
        timeout=WAIT,
        interval=0.05,
        message="the turn never settled",
    )
    return _row(message_id)


async def _streaming(app: FastAPI, message_id: uuid.UUID) -> None:
    async def seen() -> bool:
        entries = await app.state.turn_log.read_after(message_id, 0)
        return any(e.event == "text-delta" for e in entries)

    deadline = asyncio.get_running_loop().time() + WAIT
    while not await seen():
        assert asyncio.get_running_loop().time() < deadline, "no text streamed"
        await asyncio.sleep(0.05)


async def _tail_has_text(tail: Tail) -> None:
    """Wait for a `text-delta` frame, so a resume cursor is past the snapshot."""
    deadline = asyncio.get_running_loop().time() + WAIT
    while not any(event == "text-delta" for _seq, event, _data in tail.frames):
        assert asyncio.get_running_loop().time() < deadline, "no text-delta on the tail"
        await asyncio.sleep(0.05)


async def test_a_drain_lets_a_short_turn_complete(
    replicas: tuple[FastAPI, FastAPI],
) -> None:
    a, _ = replicas
    session_id = new_chat_session()
    async with _turn_worker(a) as worker, viewer(a) as client:
        message_id = await post_message(client, session_id, "!hold 1")
        await _streaming(a, message_id)
        worker.request_stop()
        row = await _settled(message_id)

    assert row.status == MessageStatus.COMPLETE
    assert _text(row) == "held"
    assert _done_at("turn", message_id) is not None


async def test_a_drain_interrupts_a_long_turn_after_the_grace_keeping_its_parts(
    replicas: tuple[FastAPI, FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(loop, "TURN_STOP_GRACE", 1.0)
    a, _ = replicas
    session_id = new_chat_session()
    async with _turn_worker(a) as worker, viewer(a) as client:
        message_id = await post_message(client, session_id, "!hold 60")
        await _streaming(a, message_id)
        worker.request_stop()
        row = await _settled(message_id)

    assert row.status == MessageStatus.INTERRUPTED
    assert _text(row) == "he"
    assert _done_at("turn", message_id) is not None


async def test_a_killed_worker_leaves_a_turn_the_reaper_interrupts_with_parts_kept(
    replicas: tuple[FastAPI, FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(status, "TURN_STALE_AFTER", timedelta(seconds=1))
    monkeypatch.setattr(loop, "INLOOP_HEARTBEAT_INTERVAL", INLOOP_HEARTBEAT)
    a, _ = replicas
    session_id = new_chat_session()
    worker = Worker(
        kinds=frozenset({"turn"}),
        caps={"turn": 2},
        tick_interval=1000.0,
        reconcile=False,
        runners=agent_runners(
            log=a.state.turn_log, runtime=DisabledRuntime(), registry=BackendRegistry()
        ),
        claim_interval=0.05,
    )
    async with viewer(a) as client:
        with as_instance(uuid.uuid4()):
            run = asyncio.create_task(worker.run())
        # A tool call is a part boundary, then the answer holds mid-stream.
        message_id = await post_message(client, session_id, "!skill study\n!hold 60")
        await _streaming(a, message_id)
        # The sink persists the whole list per flush, the open text included.
        kept = await async_wait_for(
            lambda: parts if (parts := _row(message_id).parts).get("parts") else None,
            timeout=WAIT,
            interval=0.05,
            message="the flushed parts never reached the row",
        )

        # A kill: the loop and the turn task die without a settling write.
        turns = [h.task for h in worker._held.values()]
        with (
            mock.patch.object(Worker, "_shutdown", mock.AsyncMock()),
            mock.patch.object(TurnSink, "finish", mock.AsyncMock(return_value=False)),
        ):
            run.cancel()
            await asyncio.gather(run, return_exceptions=True)
            for task in turns:
                task.cancel()
            await asyncio.gather(*turns, return_exceptions=True)
        assert status_of(message_id) == MessageStatus.STREAMING
        assert _done_at("turn", message_id) is None

        await asyncio.sleep(1.5)
        with new_session() as db:
            assert reap_stale_turns(db) == 1
            db.commit()

    row = _row(message_id)
    assert row.status == MessageStatus.INTERRUPTED
    assert row.parts == kept
    assert _done_at("turn", message_id) is not None


async def test_an_api_restart_leaves_the_turn_running_and_the_new_api_resumes(
    replicas: tuple[FastAPI, FastAPI],
) -> None:
    a, b = replicas
    session_id = new_chat_session()
    async with _turn_worker(a), viewer(b) as client_b:
        async with viewer(a) as client_a:
            message_id = await post_message(client_a, session_id, "!hold 2")
            tail = Tail(client_a, session_id, message_id)
            await tail.started()
            await _streaming(a, message_id)
            await _tail_has_text(tail)
            # Api A goes away mid-turn.
            tail._task.cancel()
            await asyncio.gather(tail._task, return_exceptions=True)
        assert status_of(message_id) == MessageStatus.STREAMING

        seen = [seq for seq, _event, _data in tail.frames if seq is not None]
        resumed = await read_events(
            client_b, session_id, message_id, last_event_id=str(max(seen))
        )
        row = await _settled(message_id)

    # Every logged event above the cursor, once and in order: no gap, no repeat.
    logged = await a.state.turn_log.read_after(message_id, max(seen))
    after = [seq for seq, _event, _data in resumed if seq is not None]
    assert after == [e.seq for e in logged]
    assert after[0] > max(seen)
    assert resumed[-1][1] == "done"
    assert row.status == MessageStatus.COMPLETE
    assert _text(row) == "held"
    assert _done_at("turn", message_id) is not None


async def test_a_stop_from_another_api_cancels_a_turn_started_on_the_first(
    replicas: tuple[FastAPI, FastAPI],
) -> None:
    a, b = replicas
    session_id = new_chat_session()
    async with _turn_worker(a), viewer(a) as client_a, viewer(b) as client_b:
        message_id = await post_message(client_a, session_id, "!hold 30")
        await _streaming(a, message_id)
        tail = Tail(client_b, session_id, message_id)
        await tail.started()

        cancelled = await client_b.post(f"{AGENT_PREFIX}/sessions/{session_id}/cancel")
        assert cancelled.json() == {"cancelled": True}
        frames = await tail.finished()
        row = await _settled(message_id)

    assert "failure" not in [e for _s, e, _d in frames]
    assert frames[-1][1] == "done"
    assert frames[-1][2]["outcome"] == "cancelled"
    assert row.status == MessageStatus.CANCELLED
    assert _text(row) == "he"
    assert _done_at("turn", message_id) is not None


async def test_a_turn_only_worker_runs_a_turn_and_leaves_a_run_job_unclaimed(
    replicas: tuple[FastAPI, FastAPI],
) -> None:
    a, _ = replicas
    run_ref = uuid.uuid4()
    with new_session() as db:
        jobs.enqueue(db, "run", run_ref, group_key=None)
        db.commit()
    session_id = new_chat_session()
    async with _turn_worker(a), viewer(a) as client:
        message_id = await post_message(client, session_id, "hello")
        row = await _settled(message_id)

    assert row.status == MessageStatus.COMPLETE
    assert _text(row) == "ok"
    assert _done_at("turn", message_id) is not None
    with new_session() as db:
        job = db.query(Job).filter_by(kind="run", ref_id=run_ref).one()
        assert job.claimed_by is None
        assert job.done_at is None
