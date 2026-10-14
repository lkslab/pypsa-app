"""HTTP/SSE helpers the eval modules share to drive one agent turn."""

import json
from typing import Any

import httpx

from pypsa_app.backend.settings import API_V1_PREFIX

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"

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
    """Post one prompt and collect every SSE event of the turn, in order.

    Parses this app's own `/events` route: a real streaming GET against the
    live server (see `conftest.py::live_base_url`), not a buffered one.
    """
    started = await http.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": prompt}
    )
    assert started.status_code == 200, started.text
    message_id = started.json()["message_id"]

    events: list[TurnEvent] = []
    async with http.stream(
        "GET",
        f"{AGENT_PREFIX}/sessions/{session_id}/events",
        params={"message": message_id},
    ) as response:
        assert response.status_code == 200, await response.aread()
        event_name = ""
        async for line in response.aiter_lines():
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:") and event_name:
                events.append((event_name, json.loads(line[len("data:") :].strip())))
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
