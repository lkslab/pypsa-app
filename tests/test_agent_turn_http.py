"""A turn over the api's HTTP surface, run by the worker in the test's own loop.

The viewer posts a message, an SSE client tails the turn, and a `serving_worker`
claims the `turn` job and runs it against the fakellm server. Everything shares one
event loop through `StreamingASGITransport`.
"""

import asyncio
import uuid
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentMessage, AgentSession, Job, MessageStatus
from pypsa_app.backend.services.agent import llm
from pypsa_app.backend.services.agent.status import OPEN_STATUSES
from pypsa_app.backend.services.agent.turn_log import MemoryTurnLog
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from runner.percall.runtime import DisabledRuntime
from tests.helpers.fakellm_server import make_fakellm_ready
from tests.helpers.turn_api import (
    AGENT_PREFIX,
    WAIT,
    Frame,
    Tail,
    new_chat_session,
    post_message,
    read_events,
    status_of,
    viewer,
)
from tests.helpers.users import admin_user, authenticate_as
from tests.helpers.waiting import async_wait_for
from tests.helpers.worker import serving_worker


@pytest.fixture(autouse=True)
def _isolate_discovery() -> None:
    llm._discovery_cache.clear()


@pytest.fixture
def api(app_factory, monkeypatch: pytest.MonkeyPatch, fakellm_server: str) -> FastAPI:
    app = app_factory((agent_router, AGENT_PREFIX))
    make_fakellm_ready(monkeypatch, fakellm_server)
    with new_session() as db:
        authenticate_as(app, admin_user(db))
    app.state.turn_log = MemoryTurnLog()
    return app


def _worker(api: FastAPI) -> Any:
    return serving_worker(
        kinds=frozenset({"turn"}),
        log=api.state.turn_log,
        runtime=DisabledRuntime(),
        registry=BackendRegistry(),
    )


def _names(frames: list[Frame]) -> list[str]:
    return [event for _seq, event, _data in frames]


def _compaction_parts(frames: list[Frame]) -> list[dict[str, Any]]:
    return [
        d["part"]
        for _s, e, d in frames
        if e == "part" and d["part"]["type"] == "compaction"
    ]


async def _settled(message_id: uuid.UUID) -> MessageStatus:
    status = await async_wait_for(
        lambda: (
            s
            if (s := status_of(message_id)) is not None and s not in OPEN_STATUSES
            else None
        ),
        timeout=WAIT,
        interval=0.05,
        message="the turn never settled",
    )
    assert status is not None
    return status


async def _streaming(api: FastAPI, message_id: uuid.UUID) -> None:
    """Wait until the turn's first text reached the log, so it is mid-stream."""
    deadline = asyncio.get_running_loop().time() + WAIT
    while True:
        entries = await api.state.turn_log.read_after(message_id, 0)
        if any(e.event == "text-delta" for e in entries):
            return
        assert asyncio.get_running_loop().time() < deadline, "no text streamed"
        await asyncio.sleep(0.05)


def _job(message_id: uuid.UUID) -> Job | None:
    with new_session() as db:
        return db.scalar(
            select(Job).where(Job.kind == "turn", Job.ref_id == message_id)
        )


def _row(message_id: uuid.UUID) -> AgentMessage:
    with new_session() as db:
        row = db.get(AgentMessage, message_id)
        assert row is not None
        return row


async def test_a_posted_message_returns_its_id_before_the_turn_ends(
    api: FastAPI,
) -> None:
    session_id = new_chat_session()
    async with _worker(api), viewer(api) as client:
        message_id = await post_message(client, session_id, "!hold 1")
        await _streaming(api, message_id)
        assert status_of(message_id) == MessageStatus.STREAMING

        assert await _settled(message_id) == MessageStatus.COMPLETE

    assert _row(message_id).parts["parts"][0]["text"] == "held"


async def test_a_posted_message_is_queued_with_its_job_until_a_worker_claims_it(
    api: FastAPI,
) -> None:
    session_id = new_chat_session()
    async with viewer(api) as client:
        message_id = await post_message(client, session_id)

    assert status_of(message_id) == MessageStatus.QUEUED
    job = _job(message_id)
    assert job is not None
    assert (job.done_at, job.group_key) == (None, f"session:{session_id}")


async def test_sse_delivers_ids_and_ends_in_done_after_the_row_is_complete(
    api: FastAPI,
) -> None:
    session_id = new_chat_session()
    async with _worker(api), viewer(api) as client:
        message_id = await post_message(client, session_id, "!hold 1")
        await _streaming(api, message_id)
        tail = Tail(client, session_id, message_id)
        await tail.started()
        frames = await tail.finished()

    names = _names(frames)
    assert names[0] == "snapshot"
    assert names[-1] == "done"
    assert "text-delta" in names
    assert all(seq is not None for seq, _e, _d in frames[:-1])
    seqs = [seq for seq, _e, _d in frames[1:-1]]
    assert seqs == sorted(seqs)
    assert status_of(message_id) == MessageStatus.COMPLETE


async def test_a_reconnect_with_last_event_id_gets_only_later_events(
    api: FastAPI,
) -> None:
    session_id = new_chat_session()
    async with _worker(api), viewer(api) as client:
        message_id = await post_message(client, session_id)
        await _settled(message_id)
        everything = await read_events(
            client, session_id, message_id, last_event_id="0"
        )
        cursor = everything[1][0]
        later = await read_events(
            client, session_id, message_id, last_event_id=str(cursor)
        )
        malformed = await read_events(client, session_id, message_id, last_event_id="x")

    assert _names(everything)[-1] == "done"
    assert later == everything[2:]
    # A header that is no integer is no cursor: a fresh join on a settled row
    # replays the log past parts_seq.
    assert _names(malformed)[-1] == "done"
    assert len(malformed) <= len(everything)


async def test_a_fresh_join_mid_turn_gets_the_snapshot_then_the_tail(
    api: FastAPI,
) -> None:
    session_id = new_chat_session()
    async with _worker(api), viewer(api) as client:
        message_id = await post_message(client, session_id, "!hold 1")
        await _streaming(api, message_id)
        tail = Tail(client, session_id, message_id)
        await tail.started()
        frames = await tail.finished()

    snapshot = frames[0]
    assert snapshot[1] == "snapshot"
    assert isinstance(snapshot[2]["parts"], list)
    assert _names(frames)[-1] == "done"
    assert frames[1][0] is not None
    assert frames[1][0] > (snapshot[0] or 0)


async def test_the_first_event_arrives_without_waiting_for_the_poll(
    api: FastAPI,
) -> None:
    """With a 60 s poll only the enqueue nudge can start the turn within seconds."""
    session_id = new_chat_session()
    poll = 60.0
    worker = serving_worker(
        kinds=frozenset({"turn"}),
        log=api.state.turn_log,
        runtime=DisabledRuntime(),
        registry=BackendRegistry(),
        claim_interval=poll,
    )
    async with worker, viewer(api) as client:
        await asyncio.sleep(0.2)  # the worker's first pass is over, it waits
        loop = asyncio.get_running_loop()
        posted = loop.time()
        message_id = await post_message(client, session_id, "!hold 1")
        tail = Tail(client, session_id, message_id)
        await tail.started()

        def streamed() -> bool:
            # A snapshot with a seq means the turn streamed before the join.
            frames = tail.frames
            return len(frames) > 1 or bool(frames and frames[0][0])

        await async_wait_for(
            lambda: streamed() or None,
            timeout=WAIT,
            interval=0.01,
            message="the turn never streamed",
        )
        # A loaded CI runner takes seconds to stream, still far short of the poll.
        assert loop.time() - posted < poll / 6
        await tail.finished()


async def test_a_second_message_while_one_is_queued_answers_409(api: FastAPI) -> None:
    session_id = new_chat_session()
    async with viewer(api) as client:
        first = await post_message(client, session_id)
        second = await client.post(
            f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "again"}
        )

    assert second.status_code == 409
    with new_session() as db:
        rows = db.scalars(
            select(AgentMessage).where(AgentMessage.session_id == session_id)
        ).all()
    assert {r.id for r in rows if r.role == "assistant"} == {first}


async def test_a_second_message_while_one_streams_answers_409(api: FastAPI) -> None:
    session_id = new_chat_session()
    async with _worker(api), viewer(api) as client:
        message_id = await post_message(client, session_id, "!hold 30")
        await _streaming(api, message_id)

        second = await client.post(
            f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": "again"}
        )
        await client.post(f"{AGENT_PREFIX}/sessions/{session_id}/cancel")
        await _settled(message_id)

    assert second.status_code == 409


async def test_cancel_stops_a_streaming_turn_keeps_its_parts_and_ends_the_stream(
    api: FastAPI,
) -> None:
    session_id = new_chat_session()
    async with _worker(api), viewer(api) as client:
        message_id = await post_message(client, session_id, "!hold 30")
        await _streaming(api, message_id)
        tail = Tail(client, session_id, message_id)
        await tail.started()

        cancelled = await client.post(f"{AGENT_PREFIX}/sessions/{session_id}/cancel")
        assert cancelled.json() == {"cancelled": True}
        frames = await tail.finished()
        await _settled(message_id)
        again = await client.post(f"{AGENT_PREFIX}/sessions/{session_id}/cancel")

    assert "failure" not in _names(frames)
    assert _names(frames)[-1] == "done"
    assert frames[-1][2]["outcome"] == "cancelled"
    row = _row(message_id)
    assert row.status == MessageStatus.CANCELLED
    assert row.parts["parts"][0]["text"] == "he"
    job = _job(message_id)
    assert job is not None
    assert job.done_at is not None
    assert again.json() == {"cancelled": False}


async def test_cancel_of_a_never_claimed_turn_settles_it_without_a_worker(
    api: FastAPI,
) -> None:
    session_id = new_chat_session()
    async with viewer(api) as client:
        message_id = await post_message(client, session_id)

        cancelled = await client.post(f"{AGENT_PREFIX}/sessions/{session_id}/cancel")
        frames = await read_events(client, session_id, message_id)

    assert cancelled.json() == {"cancelled": True}
    assert status_of(message_id) == MessageStatus.CANCELLED
    job = _job(message_id)
    assert job is not None
    assert job.done_at is not None
    # The stream ends at once, not after the SSE wait.
    assert _names(frames) == ["done"]
    assert frames[0][2] == {"event": "done", "outcome": "cancelled"}


async def test_dropping_the_sse_connection_leaves_the_turn_running(
    api: FastAPI,
) -> None:
    session_id = new_chat_session()
    async with _worker(api), viewer(api) as client:
        message_id = await post_message(client, session_id, "!hold 1")
        await _streaming(api, message_id)
        async with client.stream(
            "GET",
            f"{AGENT_PREFIX}/sessions/{session_id}/events",
            params={"message": str(message_id)},
        ) as response:
            async for _chunk in response.aiter_text():
                break

        assert status_of(message_id) == MessageStatus.STREAMING
        assert await _settled(message_id) == MessageStatus.COMPLETE


async def test_deleting_the_session_mid_turn_ends_the_turn_and_closes_its_job(
    api: FastAPI,
) -> None:
    session_id = new_chat_session()
    async with _worker(api), viewer(api) as client:
        message_id = await post_message(client, session_id, "!hold 2")
        await _streaming(api, message_id)

        deleted = await client.delete(f"{AGENT_PREFIX}/sessions/{session_id}")
        assert deleted.status_code == 204

        def closed() -> bool | None:
            job = _job(message_id)
            return (job is not None and job.done_at is not None) or None

        await async_wait_for(closed, timeout=WAIT, interval=0.05)

    assert status_of(message_id) is None


async def test_the_first_exchange_titles_the_session_and_the_title_precedes_done(
    api: FastAPI,
) -> None:
    session_id = new_chat_session()
    async with _worker(api), viewer(api) as client:
        message_id = await post_message(client, session_id, "What is the peak load?")
        await _settled(message_id)
        frames = await read_events(client, session_id, message_id, last_event_id="0")

    names = _names(frames)
    assert names.index("title") < names.index("done")
    with new_session() as db:
        session = db.get(AgentSession, session_id)
        assert session is not None
        assert session.name == "ok"


async def test_a_long_history_is_compacted_into_a_summary_and_the_tail(
    api: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pypsa_app.backend.agent.turn_job.COMPACT_AT_TOKENS", 0)
    session_id = new_chat_session()
    ids: list[uuid.UUID] = []
    frames: list[list[Frame]] = []
    async with _worker(api), viewer(api) as client:
        for text in ("q-one-xyz", "q-two-xyz", "q-three-xyz"):
            message_id = await post_message(client, session_id, text)
            await _settled(message_id)
            frames.append(
                await read_events(client, session_id, message_id, last_event_id="0")
            )
            ids.append(message_id)

    assert all(status_of(i) == MessageStatus.COMPLETE for i in ids)
    # Turn 1 had no history, so nothing to compact.
    assert _compaction_parts(frames[0]) == []
    # Turn 2 compacted turn 1 away.
    turn2 = _row(ids[1])
    assert turn2.compact_summary
    assert {"type": "compaction"} in turn2.parts["parts"]
    assert len(_compaction_parts(frames[1])) == 1
