"""Tests for acting-as-the-user, personas, new sessions, compose, sim-reply."""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import httpx
from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel

from testbench.acting import dialog_from_messages
from testbench.api import create_app
from testbench.client import AppClient, iter_sse
from testbench.config import BenchConfig
from testbench.evals.personas import load_personas
from testbench.evals.sim import SimUser
from testbench.store import SpanStore
from tests.fake_app import FakeApp, FakeTurn

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from fastapi import FastAPI
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models.function import AgentInfo

# The relayed frames of one plain turn: it queues, starts streaming, writes its
# text, then settles.
_TURN_FRAME_EVENTS = ("message", "message", "text-delta", "message")


async def _session_id(app: FastAPI, name: str = "s") -> UUID:
    client: AppClient = app.state.client
    row = await client.create_session(uuid4(), name)
    return UUID(str(row["id"]))


@asynccontextmanager
async def _app_with_sim(
    tmp_path: Path, sim: SimUser | None
) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient, FakeApp]]:
    """A `testbench_app`-shaped harness with a `SimUser` injected up front."""
    config = BenchConfig(results_dir=tmp_path)
    store = SpanStore(Path(":memory:"))
    fake = FakeApp()
    async with AppClient(config, transport=fake.transport) as client:
        app = create_app(config, store=store, client=client, sim=sim)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as http_client:
            yield app, http_client, fake
    store.close()


def _echoing_sim(seen_prompts: list[str]) -> SimUser:
    """A `SimUser` over a `FunctionModel` that records the prompt it saw and
    always replies with a fixed line."""

    def function(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del info
        last = messages[-1]
        prompt = next(p for p in last.parts if isinstance(p, UserPromptPart))
        seen_prompts.append(str(prompt.content))
        return ModelResponse(parts=[TextPart(content="I have what I need, thanks!")])

    config = BenchConfig(sim_api_key="unused-model-is-injected")
    return SimUser(config, model=FunctionModel(function))


def _failing_sim() -> SimUser:
    """A `SimUser` whose model always raises, simulating a provider failure
    (bad key, rate limit, timeout) surfacing through pydantic-ai."""

    def function(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        del messages, info
        raise ModelHTTPError(status_code=429, model_name="claude-sonnet-4-5")

    config = BenchConfig(sim_api_key="unused-model-is-injected")
    return SimUser(config, model=FunctionModel(function))


# ── personas ──────────────────────────────────────────────────────────────────


async def test_personas_lists_every_candidate_and_flags_the_scripted_one(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app
    candidates = load_personas()

    response = await http_client.get("/api/personas")

    assert response.status_code == httpx.codes.OK
    body = response.json()
    assert [p["key"] for p in body] == [c.key for c in candidates]
    by_key = {p["key"]: p for p in body}
    assert by_key["capacity-expansion"]["has_followup"] is True
    assert by_key["locational-electricity-markets"]["has_followup"] is False


# ── dialog_from_messages ──────────────────────────────────────────────────────


def test_dialog_from_messages_maps_event_rows_to_the_consultant_side() -> None:
    def _row(role: str, text: str | None) -> dict[str, Any]:
        parts = [{"type": "text", "text": text}] if text is not None else []
        return {"role": role, "parts": {"version": 1, "parts": parts}}

    rows = [
        _row("user", "hi"),
        _row("assistant", "hello"),
        _row("event", "Run finished"),
        _row("assistant", "here are the results"),
        _row("user", ""),
    ]

    dialog = dialog_from_messages(rows)

    assert dialog == [
        ("user", "hi"),
        ("consultant", "hello"),
        ("consultant", "Run finished"),
        ("consultant", "here are the results"),
    ]


# ── POST /api/sessions ────────────────────────────────────────────────────────


async def test_create_session_forwards_fields_and_returns_merged_row(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app
    project_id = uuid4()

    response = await http_client.post(
        "/api/sessions",
        json={
            "project_id": str(project_id),
            "name": "acting session",
            "model": "claude",
            "instructions": "be terse",
        },
    )

    assert response.status_code == httpx.codes.CREATED
    body = response.json()
    assert body["name"] == "acting session"
    assert body["model"] == "claude"
    assert body["project_id"] == str(project_id)
    assert body["known_to_app"] is True
    assert body["turns"] == 0
    assert body["input_tokens"] == 0
    assert body["output_tokens"] == 0
    assert body["last_span_at"] is None
    assert UUID(body["id"])


async def test_create_session_422s_on_malformed_project_id(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app

    response = await http_client.post(
        "/api/sessions", json={"project_id": "not-a-uuid"}
    )

    assert response.status_code == httpx.codes.UNPROCESSABLE_ENTITY


# ── POST /api/sessions/{id}/compose ───────────────────────────────────────────


async def test_compose_streams_message_then_relayed_frames_then_end(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = testbench_app
    session_id = await _session_id(app)
    fake.script(session_id, [FakeTurn(text="hello")])

    async with http_client.stream(
        "POST",
        f"/api/sessions/{session_id}/compose",
        json={"content": "hi there"},
    ) as response:
        frames = [frame async for frame in iter_sse(response)]

    assert frames[0][0] == "message"
    message_id = frames[0][1]["message_id"]
    assert [event for event, _data in frames[1:-1]] == list(_TURN_FRAME_EVENTS)
    assert frames[-1] == ("end", {})

    rows = fake.messages[session_id]
    assert rows[0]["role"] == "user"
    assert rows[0]["parts"]["parts"][0]["text"] == "hi there"
    assert rows[1]["id"] == message_id


async def test_compose_relays_only_its_own_frames_and_stops_at_the_terminal_one(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = testbench_app
    session_id = await _session_id(app)
    fake.script(session_id, [FakeTurn(text="hello")])
    other = str(uuid4())
    fake.frame_noise(
        session_id,
        before=[{"event": "text-delta", "message_id": other, "delta": "before"}],
        after=[{"event": "text-delta", "message_id": other, "delta": "after"}],
    )

    async with http_client.stream(
        "POST", f"/api/sessions/{session_id}/compose", json={"content": "hi"}
    ) as response:
        frames = [frame async for frame in iter_sse(response)]

    assert [event for event, _data in frames[1:-1]] == list(_TURN_FRAME_EVENTS)
    assert other not in json.dumps(frames)
    assert frames[-2][1]["message"]["status"] == "complete"
    assert frames[-1] == ("end", {})


async def test_compose_opens_the_stream_before_it_posts(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = testbench_app
    session_id = await _session_id(app)
    fake.script(session_id, [FakeTurn(text="hello")])

    async with http_client.stream(
        "POST", f"/api/sessions/{session_id}/compose", json={"content": "hi"}
    ) as response:
        frames = [frame async for frame in iter_sse(response)]

    stream_path = f"/api/v1/agent/sessions/{session_id}/stream"
    post_path = f"/api/v1/agent/sessions/{session_id}/messages"
    calls = fake.calls
    assert calls.index(("GET", stream_path)) < calls.index(("POST", post_path))
    # The turn's very first frame, logged by the post, reached the relay.
    assert frames[1][1]["message"]["status"] == "queued"


async def test_compose_502s_before_any_frame_when_app_unreachable(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, fake = testbench_app
    fake.unreachable = True

    response = await http_client.post(
        f"/api/sessions/{uuid4()}/compose", json={"content": "hi"}
    )

    assert response.status_code == httpx.codes.BAD_GATEWAY
    assert response.json()["detail"] == "app unreachable"


async def test_compose_yields_error_frame_then_end_on_mid_stream_failure(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, fake = testbench_app
    session_id = await _session_id(app)
    fake.script(session_id, [FakeTurn(text="hello")])
    fake.fail_mid_stream(session_id)

    async with http_client.stream(
        "POST",
        f"/api/sessions/{session_id}/compose",
        json={"content": "hi there"},
    ) as response:
        frames = [frame async for frame in iter_sse(response)]

    assert frames[0][0] == "message"
    assert frames[1][0] == "message"
    assert frames[2][0] == "error"
    assert frames[2][1]["detail"]
    assert frames[-1] == ("end", {})


# ── POST /api/sessions/{id}/sim-reply ─────────────────────────────────────────


async def test_sim_reply_streams_sim_frame_then_message_frames_dialog_reaches_model(
    tmp_path: Path,
) -> None:
    seen_prompts: list[str] = []
    sim = _echoing_sim(seen_prompts)

    async with _app_with_sim(tmp_path, sim) as (app, http_client, fake):
        session_id = await _session_id(app)
        fake.script(session_id, [FakeTurn(text="How can I help?")])
        await app.state.client.send(session_id, "hello")
        fake.script(session_id, [FakeTurn(text="assistant reply to sim")])
        persona_key = load_personas()[0].key

        async with http_client.stream(
            "POST",
            f"/api/sessions/{session_id}/sim-reply",
            json={"persona": persona_key},
        ) as response:
            frames = [frame async for frame in iter_sse(response)]

    assert frames[0][0] == "sim"
    assert frames[0][1]["text"] == "I have what I need, thanks!"
    assert "tokens" in frames[0][1]
    assert frames[1][0] == "message"
    assert [event for event, _data in frames[2:-1]] == list(_TURN_FRAME_EVENTS)
    assert frames[-1] == ("end", {})

    rows = fake.messages[session_id]
    assert rows[2]["role"] == "user"
    assert rows[2]["parts"]["parts"][0]["text"] == "I have what I need, thanks!"

    assert len(seen_prompts) == 1
    assert "hello" in seen_prompts[0]
    assert "How can I help?" in seen_prompts[0]


async def test_sim_reply_502s_before_any_frame_when_app_unreachable(
    tmp_path: Path,
) -> None:
    sim = _echoing_sim([])
    persona_key = load_personas()[0].key

    async with _app_with_sim(tmp_path, sim) as (_app, http_client, fake):
        fake.unreachable = True

        response = await http_client.post(
            f"/api/sessions/{uuid4()}/sim-reply", json={"persona": persona_key}
        )

    assert response.status_code == httpx.codes.BAD_GATEWAY
    assert response.json()["detail"] == "app unreachable"


async def test_sim_reply_404s_on_an_unknown_persona(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    session_id = await _session_id(app)

    response = await http_client.post(
        f"/api/sessions/{session_id}/sim-reply", json={"persona": "not-a-real-key"}
    )

    assert response.status_code == httpx.codes.NOT_FOUND


async def test_sim_reply_409s_when_no_sim_key_and_none_injected(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    session_id = await _session_id(app)
    persona_key = load_personas()[0].key

    response = await http_client.post(
        f"/api/sessions/{session_id}/sim-reply", json={"persona": persona_key}
    )

    assert response.status_code == httpx.codes.CONFLICT
    assert "TESTBENCH_SIM_API_KEY" in response.json()["detail"]


async def test_sim_reply_502s_with_actionable_detail_when_the_sim_model_fails(
    tmp_path: Path,
) -> None:
    sim = _failing_sim()
    persona_key = load_personas()[0].key

    async with _app_with_sim(tmp_path, sim) as (app, http_client, _fake):
        session_id = await _session_id(app)

        response = await http_client.post(
            f"/api/sessions/{session_id}/sim-reply", json={"persona": persona_key}
        )

    assert response.status_code == httpx.codes.BAD_GATEWAY
    detail = response.json()["detail"]
    assert "claude-sonnet-4-5" in detail
    assert sim._config.sim_base_url in detail
