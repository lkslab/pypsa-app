"""A turn over the api's HTTP surface with an in-process agent pushing into it.

The viewer posts a message, an SSE client tails the turn, and a `FakeAgent`
(or the real agent app) runs it detached, pushing through the api's own push
route. Everything shares one event loop through `StreamingASGITransport`.
"""

import asyncio
from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy import select

from agent.main import create_app as create_agent_app
from agent.push import HttpPushSink
from agent.tools import agent as agent_instance
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentMessage, AgentSession, MessageStatus
from pypsa_app.backend.services.agent import endpoint, llm
from pypsa_app.backend.services.agent.turn_log import MemoryTurnLog
from runner.percall.runtime import ProcessRuntime
from tests.helpers.agent_asgi import StreamingASGITransport
from tests.helpers.fake_agent import Emit, FakeAgent, Pause, delta
from tests.helpers.turn_api import (
    AGENT_PREFIX,
    WAIT,
    Tail,
    make_ready,
    new_chat_session,
    post_message,
    read_events,
    status_of,
    viewer,
)
from tests.helpers.users import admin_user, cookie_or_bearer_as
from tests.helpers.waiting import async_wait_for


@pytest.fixture(autouse=True)
def _isolate_discovery() -> None:
    llm._discovery_cache.clear()


@pytest.fixture
def api(app_factory, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    app = app_factory(
        (agent_router, AGENT_PREFIX),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
        agent_app_url="http://api",
    )
    make_ready(monkeypatch)
    with new_session() as db:
        cookie_or_bearer_as(app, admin_user(db))
    app.state.turn_log = MemoryTurnLog()
    return app


@pytest.fixture
async def fake(api: FastAPI) -> AsyncIterator[FakeAgent]:
    agent = FakeAgent(api)
    agent.configure()
    yield agent
    await agent.aclose()


def _names(frames: list) -> list[str]:
    return [event for _seq, event, _data in frames]


async def _held(fake: FakeAgent, event: str) -> None:
    """Wait until the fake has pushed an ``event``, so its next step is the pause."""
    await async_wait_for(
        lambda: any(e.event == event for b in fake.pushes for e in b.events) or None,
        timeout=WAIT,
    )


async def test_a_posted_message_returns_its_id_before_the_turn_ends(
    api: FastAPI, fake: FakeAgent
) -> None:
    gate = asyncio.Event()
    fake.script = [delta("a"), Pause(gate)]
    session_id = new_chat_session()
    async with viewer(api) as client:
        message_id = await post_message(client, session_id)
        await _held(fake, "text-delta")
        assert status_of(message_id) == MessageStatus.STREAMING

        gate.set()
        await fake.settled()

    assert status_of(message_id) == MessageStatus.COMPLETE
    assert len(fake.requests) == 1
    assert fake.requests[0].timeout > 0


async def test_sse_delivers_ids_and_ends_in_done_after_the_row_is_complete(
    api: FastAPI, fake: FakeAgent
) -> None:
    gate = asyncio.Event()
    fake.script = [delta("a"), Pause(gate), delta("b")]
    session_id = new_chat_session()
    async with viewer(api) as client:
        message_id = await post_message(client, session_id)
        await _held(fake, "text-delta")
        tail = Tail(client, session_id, message_id)
        await tail.started()
        gate.set()
        frames = await tail.finished()

    # The open text part is not folded into the row yet, so it rides the tail.
    assert _names(frames) == ["snapshot", "text-delta", "text-delta", "done"]
    assert [seq for seq, _e, _d in frames[1:3]] == [1, 2]
    assert frames[2][2] == {"delta": "b"}
    assert all(seq is not None for seq, _e, _d in frames[:-1])
    assert status_of(message_id) == MessageStatus.COMPLETE


async def test_a_reconnect_with_last_event_id_gets_only_later_events(
    api: FastAPI, fake: FakeAgent
) -> None:
    fake.script = [delta("a"), delta("b"), delta("c")]
    session_id = new_chat_session()
    async with viewer(api) as client:
        message_id = await post_message(client, session_id)
        await fake.settled()
        everything = await read_events(
            client, session_id, message_id, last_event_id="0"
        )
        later = await read_events(client, session_id, message_id, last_event_id="2")
        malformed = await read_events(client, session_id, message_id, last_event_id="x")

    assert [seq for seq, _e, _d in everything][:3] == [1, 2, 3]
    assert [(seq, event) for seq, event, _d in later] == [
        (3, "text-delta"),
        (everything[-1][0], "done"),
    ]
    # A header that is no integer is no cursor: a fresh join on a settled row
    # replays the log past parts_seq, which is just the done.
    assert malformed == [(everything[-1][0], "done", {})]


async def test_a_fresh_join_mid_turn_gets_the_snapshot_then_the_tail(
    api: FastAPI, fake: FakeAgent
) -> None:
    gate = asyncio.Event()
    fake.script = [
        delta("looking"),
        Emit("tool-call", {"id": "c1", "name": "list_runs", "args": {}}),
        Pause(gate),
        delta(" done"),
    ]
    session_id = new_chat_session()
    async with viewer(api) as client:
        message_id = await post_message(client, session_id)
        await _held(fake, "tool-call")
        tail = Tail(client, session_id, message_id)
        await tail.started()
        gate.set()
        frames = await tail.finished()

    snapshot = frames[0]
    assert snapshot[1] == "snapshot"
    assert snapshot[0] == 2
    assert [p["type"] for p in snapshot[2]["parts"]] == ["text", "tool-call"]
    assert snapshot[2]["parts"][1]["id"] == "c1"
    assert _names(frames[1:]) == ["text-delta", "done"]
    assert frames[1][0] == 3


async def test_cancel_sets_the_flag_and_the_turn_ends_cancelled(
    api: FastAPI, fake: FakeAgent
) -> None:
    fake.script = [delta("a"), Pause(asyncio.Event())]
    session_id = new_chat_session()
    async with viewer(api) as client:
        message_id = await post_message(client, session_id)
        await _held(fake, "text-delta")
        tail = Tail(client, session_id, message_id)
        await tail.started()

        cancelled = await client.post(f"{AGENT_PREFIX}/sessions/{session_id}/cancel")
        assert cancelled.json() == {"cancelled": True}
        frames = await tail.finished()
        again = await client.post(f"{AGENT_PREFIX}/sessions/{session_id}/cancel")
        await fake.settled()

    error = next(d for _s, e, d in frames if e == "error")
    assert error["kind"] == "cancelled"
    assert _names(frames)[-1] == "done"
    assert status_of(message_id) == MessageStatus.CANCELLED
    assert again.json() == {"cancelled": False}


async def test_a_resent_final_batch_leaves_one_settle_and_one_done(
    api: FastAPI, fake: FakeAgent
) -> None:
    fake.script = [delta("a")]
    fake.resend_final = True
    session_id = new_chat_session()
    async with viewer(api) as client:
        message_id = await post_message(client, session_id)
        await fake.settled()
        frames = await read_events(client, session_id, message_id, last_event_id="0")

    assert _names(frames).count("done") == 1
    assert status_of(message_id) == MessageStatus.COMPLETE
    # The second final reached a settled row and was told to stop.
    assert fake.acks[-1].cancel is True
    with new_session() as db:
        row = db.get(AgentMessage, message_id)
        assert row is not None
        assert row.parts["parts"] == [{"type": "text", "text": "a"}]


async def test_an_unreachable_agent_ends_the_turn_in_error_then_done(
    api: FastAPI,
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        msg = "connection refused"
        raise httpx.ConnectError(msg, request=request)

    endpoint.configure("http://agent", lambda: httpx.MockTransport(refuse))
    session_id = new_chat_session()
    async with viewer(api) as client:
        message_id = await post_message(client, session_id)
        frames = await read_events(client, session_id, message_id)

    assert _names(frames) == ["error", "done"]
    assert frames[0][2]["kind"] == "service"
    assert status_of(message_id) == MessageStatus.ERROR


async def test_dropping_the_sse_connection_leaves_the_turn_running(
    api: FastAPI, fake: FakeAgent
) -> None:
    gate = asyncio.Event()
    fake.script = [delta("a"), Pause(gate), delta("b")]
    session_id = new_chat_session()
    async with viewer(api) as client:
        message_id = await post_message(client, session_id)
        await _held(fake, "text-delta")
        async with client.stream(
            "GET",
            f"{AGENT_PREFIX}/sessions/{session_id}/events",
            params={"message": str(message_id)},
        ) as response:
            async for _chunk in response.aiter_text():
                break

        assert status_of(message_id) == MessageStatus.STREAMING
        gate.set()
        await fake.settled()

    assert status_of(message_id) == MessageStatus.COMPLETE


async def test_deleting_the_session_mid_turn_stops_the_agent_with_a_410(
    api: FastAPI, fake: FakeAgent
) -> None:
    fake.script = [delta("a"), Pause(asyncio.Event())]
    session_id = new_chat_session()
    async with viewer(api) as client:
        message_id = await post_message(client, session_id)
        await _held(fake, "text-delta")

        deleted = await client.delete(f"{AGENT_PREFIX}/sessions/{session_id}")
        assert deleted.status_code == 204
        await fake.settled()

    assert fake.gone is True
    assert status_of(message_id) is None


async def test_the_first_exchange_carries_a_title_plan_and_title_precedes_done(
    api: FastAPI, fake: FakeAgent
) -> None:
    gate = asyncio.Event()
    fake.script = [
        delta("answer"),
        Pause(gate),
        Emit("title", {"session_title": "Peak load", "project_name": None}),
    ]
    session_id = new_chat_session()
    async with viewer(api) as client:
        message_id = await post_message(client, session_id, "What is the peak load?")
        await _held(fake, "text-delta")
        tail = Tail(client, session_id, message_id)
        await tail.started()
        gate.set()
        frames = await tail.finished()

    plan = fake.requests[0].title
    assert plan is not None
    assert (plan.kind, plan.user_text) == ("first", "What is the peak load?")
    names = _names(frames)
    assert names.index("title") < names.index("done")
    with new_session() as db:
        session = db.scalar(select(AgentSession).where(AgentSession.id == session_id))
        assert session is not None
        assert session.name == "Peak load"


async def test_the_real_agent_completes_a_turn_end_to_end(
    api: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    def sink_factory(request):
        return HttpPushSink(
            "http://api",
            request.app.turn_token,
            request.message_id,
            transport=StreamingASGITransport(api),
        )

    async def stream(
        messages: list[ModelMessage], info: AgentInfo
    ) -> AsyncIterator[str]:
        yield "Hello "
        yield "world"

    agent_app = create_agent_app(runtime=ProcessRuntime(), sink_factory=sink_factory)
    async with agent_app.router.lifespan_context(agent_app):
        endpoint.configure("http://agent", lambda: StreamingASGITransport(agent_app))
        session_id = new_chat_session()
        with agent_instance.override(model=FunctionModel(stream_function=stream)):
            async with viewer(api) as client:
                message_id = await post_message(client, session_id)
                frames = await read_events(
                    client, session_id, message_id, last_event_id="0"
                )
    assert _names(frames)[-1] == "done"
    assert status_of(message_id) == MessageStatus.COMPLETE
    with new_session() as db:
        row = db.get(AgentMessage, message_id)
        assert row is not None
        text = "".join(p["text"] for p in row.parts["parts"] if p["type"] == "text")
    assert text == "Hello world"
