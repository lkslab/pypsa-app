"""The worker's lifecycle with turns in flight, driven over the api routes: drain, kill,
api restart and two replicas, each asserting the row, its kept parts and the job."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import replace
from datetime import timedelta
from typing import TYPE_CHECKING
from unittest import mock

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from pypsa_app.backend import jobs
from pypsa_app.backend.api.error_handlers import install_exception_handlers
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import db_now, new_session
from pypsa_app.backend.liveness import as_instance
from pypsa_app.backend.models import OPEN_STATUSES, AgentMessage, Job, MessageStatus
from pypsa_app.backend.services.agent.session_log import ZERO_ID, MemorySessionLog
from pypsa_app.backend.services.agent.status import reap_stale_turns
from pypsa_app.backend.services.agent.turn_sink import TurnSink
from pypsa_app.worker.loop import Worker
from pypsa_app.worker.timing import REAL
from tests.support.fakes.fakellm_endpoint import make_fakellm_ready
from tests.support.turn_api import (
    AGENT_PREFIX,
    WAIT,
    Tail,
    new_chat_session,
    post_message,
    status_of,
    viewer,
)
from tests.support.users import admin_user, authenticate_as
from tests.support.waiting import async_wait_for
from tests.support.worker import INLOOP_HEARTBEAT, inloop_runners, serving_worker

if TYPE_CHECKING:
    from fastapi import APIRouter

    from pypsa_app.backend.settings import JobKind
    from pypsa_app.worker.timing import Timing


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((agent_router, AGENT_PREFIX),)


@pytest.fixture
def replicas(app: FastAPI, fakellm_server: str) -> tuple[FastAPI, FastAPI]:
    """Two api replicas on one database and one turn log."""
    a = app
    make_fakellm_ready(fakellm_server)
    a.state.session_log = MemorySessionLog()
    b = FastAPI()
    install_exception_handlers(b)
    b.include_router(agent_router, prefix=AGENT_PREFIX)
    b.state.session_log = a.state.session_log
    with new_session() as db:
        user = admin_user(db)
    for app in (a, b):
        authenticate_as(app, user)
    return a, b


def _turn_worker(
    app: FastAPI,
    kinds: frozenset[JobKind] = frozenset({"turn"}),
    timing: Timing | None = None,
):
    return serving_worker(
        kinds=kinds,
        log=app.state.session_log,
        exec=None,
        timing=timing,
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


def _lease_lapsed(kind: JobKind, ref_id: uuid.UUID) -> bool:
    with new_session() as db:
        return (
            db.scalar(
                select(Job.id).where(
                    Job.kind == kind, Job.ref_id == ref_id, Job.lease_until <= db_now()
                )
            )
            is not None
        )


async def _settled(message_id: uuid.UUID) -> AgentMessage:
    await async_wait_for(
        lambda: True if status_of(message_id) not in OPEN_STATUSES else None,
        timeout=WAIT,
        interval=0.05,
        message="the turn never settled",
    )
    return _row(message_id)


async def _streaming(app: FastAPI, session_id: uuid.UUID) -> None:
    async def seen() -> bool:
        entries = await app.state.session_log.read_after(session_id, ZERO_ID)
        return any(e.event == "text-delta" for e in entries)

    async def streamed() -> bool | None:
        return await seen() or None

    await async_wait_for(
        streamed, timeout=WAIT, interval=0.05, message="no text streamed"
    )


async def _tail_has_text(tail: Tail) -> None:
    """Wait for a `text-delta` frame, so a resume cursor is past the snapshot."""
    await async_wait_for(
        lambda: (
            any(event == "text-delta" for _seq, event, _data in tail.frames) or None
        ),
        timeout=WAIT,
        interval=0.05,
        message="no text-delta on the tail",
    )


async def test_a_drain_lets_a_short_turn_complete(
    replicas: tuple[FastAPI, FastAPI],
) -> None:
    a, _ = replicas
    session_id = new_chat_session()
    async with _turn_worker(a) as worker, viewer(a) as client:
        message_id = await post_message(client, session_id, "!hold 1")
        await _streaming(a, session_id)
        worker.request_stop()
        row = await _settled(message_id)

    assert row.status == MessageStatus.COMPLETE
    assert _text(row) == "held"
    assert _done_at("turn", message_id) is not None


async def test_a_drain_interrupts_a_long_turn_after_the_grace_keeping_its_parts(
    replicas: tuple[FastAPI, FastAPI],
) -> None:
    a, _ = replicas
    session_id = new_chat_session()
    timing = replace(
        REAL, inloop_heartbeat_interval=INLOOP_HEARTBEAT, turn_stop_grace=1.0
    )
    async with _turn_worker(a, timing=timing) as worker, viewer(a) as client:
        message_id = await post_message(client, session_id, "!hold 60")
        await _streaming(a, session_id)
        worker.request_stop()
        row = await _settled(message_id)

    assert row.status == MessageStatus.INTERRUPTED
    assert _text(row) == "he"
    assert _done_at("turn", message_id) is not None


async def test_a_killed_worker_leaves_a_turn_the_reaper_interrupts_with_parts_kept(
    replicas: tuple[FastAPI, FastAPI], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(jobs.LEASE, "turn", timedelta(seconds=1))
    a, _ = replicas
    session_id = new_chat_session()
    worker = Worker(
        kinds=frozenset({"turn"}),
        caps={"turn": 2},
        tick_interval=1000.0,
        reconcile=False,
        log=a.state.session_log,
        runners=inloop_runners(log=a.state.session_log, exec=None),
        claim_interval=0.05,
        timing=replace(REAL, inloop_heartbeat_interval=INLOOP_HEARTBEAT),
    )
    async with viewer(a) as client:
        with as_instance(uuid.uuid4()):
            run = asyncio.create_task(worker.run())
        # A tool call is a part boundary, then the answer holds mid-stream.
        message_id = await post_message(client, session_id, "!skill study\n!hold 60")
        await _streaming(a, session_id)
        # The sink persists the whole list per flush, the open text included.
        await async_wait_for(
            lambda: _row(message_id).parts.get("parts") or None,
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
        # Taken after the kill: the text streams on until then.
        kept = _row(message_id).parts
        assert kept.get("parts")

        await async_wait_for(
            lambda: _lease_lapsed("turn", message_id) or None,
            timeout=WAIT,
            interval=0.05,
            message="the killed turn's lease never lapsed",
        )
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
            tail = Tail(client_a, session_id)
            await tail.started()
            message_id = await post_message(client_a, session_id, "!hold 2")
            await _streaming(a, session_id)
            await _tail_has_text(tail)
            # Api A goes away mid-turn.
            tail._task.cancel()
            await asyncio.gather(tail._task, return_exceptions=True)
        assert status_of(message_id) == MessageStatus.STREAMING

        view = (await client_b.get(f"{AGENT_PREFIX}/sessions/{session_id}")).json()
        resumed = Tail(client_b, session_id)
        await resumed.started()
        frames = await resumed.settled()
        row = await _settled(message_id)

    # Every logged frame after the view's seq, once and in order: no gap, no repeat.
    logged = await a.state.session_log.read_after(session_id, view["seq"])
    after = [seq for seq, _event, _data in frames]
    assert after == [f.id for f in logged]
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
        await _streaming(a, session_id)
        tail = Tail(client_b, session_id)
        await tail.started()

        cancelled = await client_b.post(f"{AGENT_PREFIX}/sessions/{session_id}/cancel")
        assert cancelled.json() == {"cancelled": True}
        frames = await tail.settled()
        row = await _settled(message_id)

    last = frames[-1][2]["message"]
    assert (last["id"], last["status"]) == (str(message_id), "cancelled")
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


async def test_the_worker_boots_with_the_delivery_runner_registered(
    engine_db,
) -> None:
    log = MemorySessionLog()
    assert {"turn", "delivery"} <= set(inloop_runners(log=log, exec=None))
    async with serving_worker(kinds=frozenset({"turn"}), log=log, exec=None) as worker:
        assert {"turn", "delivery"} <= worker.kinds
