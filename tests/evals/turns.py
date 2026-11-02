"""HTTP/SSE helpers the eval modules share to drive one agent turn."""

import asyncio
import json
from typing import Any

import httpx

from pypsa_app.backend.models import OPEN_STATUSES
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.turn_api import subject_of

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"

# Bounds a whole turn; a real model turn with tool calls settles well inside it.
TURN_TIMEOUT = 300

TurnEvent = tuple[str, dict[str, Any]]


async def create_session(http: httpx.AsyncClient, project_id: str) -> str:
    r = await http.post(
        f"{AGENT_PREFIX}/sessions/",
        json={"name": "eval", "project_id": project_id},
    )
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def post_turn(
    http: httpx.AsyncClient, session_id: str, prompt: str
) -> list[TurnEvent]:
    """Post one prompt and collect the reply's SSE events, in order, until it settles.

    The session stream is open before the POST, so no frame of the reply is
    missed; frames about other subjects (the user row, session, project) are
    dropped. A turn that has not settled after ``TURN_TIMEOUT`` seconds fails
    with ``TimeoutError`` instead of hanging on keepalives."""
    async with (
        asyncio.timeout(TURN_TIMEOUT),
        http.stream("GET", f"{AGENT_PREFIX}/sessions/{session_id}/stream") as response,
    ):
        assert response.status_code == 200, await response.aread()
        started = await http.post(
            f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": prompt}
        )
        assert started.status_code == 200, started.text
        message_id = started.json()["message_id"]

        events: list[TurnEvent] = []
        event_name = ""
        async for line in response.aiter_lines():
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
                continue
            if not line.startswith("data:") or not event_name:
                continue
            data = json.loads(line[len("data:") :].strip())
            if subject_of(data) != message_id:
                continue
            events.append((event_name, data))
            if (
                event_name == "message"
                and data["message"]["status"] not in OPEN_STATUSES
            ):
                break
    return events


def events_named(events: list[TurnEvent], name: str) -> list[dict[str, Any]]:
    return [data for event_name, data in events if event_name == name]


def answer_text(events: list[TurnEvent]) -> str:
    """The turn's text, with a newline wherever a tool call split two steps."""
    parts: list[str] = []
    split = False
    for name, data in events:
        if name == "text-delta":
            if split and parts:
                parts.append("\n")
            split = False
            parts.append(data["delta"])
        elif name in ("tool-call", "tool-result"):
            split = True
    return "".join(parts)
