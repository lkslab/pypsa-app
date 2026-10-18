"""Shared plumbing for the turn tests that drive the api over HTTP."""

import asyncio
import json
import uuid
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentMessage, AgentSession, MessageStatus
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.agent_llm import seed_agent_models, stub_models_fetch
from tests.helpers.streaming_asgi import StreamingASGITransport
from tests.helpers.users import add_project, admin_user

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
WAIT = 10

Frame = tuple[int | None, str, dict[str, Any]]


def make_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    """Store a usable assistant connection and one enabled model."""
    with new_session() as db:
        runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-test")
        stub_models_fetch(monkeypatch, {"data": [{"id": "m1"}]})
        seed_agent_models(db, "m1")


def new_chat_session(name: str | None = None) -> uuid.UUID:
    """A session of the admin's in a fresh project, default-named unless ``name``."""
    with new_session() as db:
        user = admin_user(db)
        project = add_project(db, user)
        session = AgentSession(user_id=user.id, project_id=project.id)
        if name is not None:
            session.name = name
        db.add(session)
        db.commit()
        return session.id


def status_of(message_id: uuid.UUID) -> MessageStatus | None:
    with new_session() as db:
        row = db.get(AgentMessage, message_id)
        return None if row is None else row.status


def viewer(app: FastAPI) -> httpx.AsyncClient:
    """A client on ``app`` that streams, as a browser tab would."""
    return httpx.AsyncClient(
        transport=StreamingASGITransport(app), base_url="http://t", timeout=WAIT
    )


def parse_frames(text: str) -> list[Frame]:
    frames: list[Frame] = []
    for block in text.split("\n\n"):
        seq: int | None = None
        event = ""
        data = "{}"
        for line in block.splitlines():
            if line.startswith("id:"):
                seq = int(line[3:])
            elif line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data = line[5:].strip()
        if event:
            frames.append((seq, event, json.loads(data)))
    return frames


async def read_events(
    client: httpx.AsyncClient,
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    *,
    last_event_id: str | None = None,
) -> list[Frame]:
    """The turn's SSE frames, read until the server ends the stream."""
    headers = {} if last_event_id is None else {"Last-Event-ID": last_event_id}
    response = await client.get(
        f"{AGENT_PREFIX}/sessions/{session_id}/events",
        params={"message": str(message_id)},
        headers=headers,
    )
    assert response.status_code == 200
    return parse_frames(response.text)


async def post_message(
    client: httpx.AsyncClient, session_id: uuid.UUID, content: str = "hi"
) -> uuid.UUID:
    response = await client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": content}
    )
    assert response.status_code == 200, response.text
    return uuid.UUID(response.json()["message_id"])


class Tail:
    """An SSE client joined to a turn, collecting frames as they arrive.

    ``started`` returns once the first frame (the snapshot of a fresh join) has
    come in, so the test knows the viewer is attached before it moves the turn
    on. ``finished`` returns every frame once the server ends the stream.
    """

    def __init__(
        self, client: httpx.AsyncClient, session_id: uuid.UUID, message_id: uuid.UUID
    ) -> None:
        self.frames: list[Frame] = []
        self._first = asyncio.Event()
        self._task = asyncio.create_task(self._run(client, session_id, message_id))

    async def _run(
        self, client: httpx.AsyncClient, session_id: uuid.UUID, message_id: uuid.UUID
    ) -> None:
        async with client.stream(
            "GET",
            f"{AGENT_PREFIX}/sessions/{session_id}/events",
            params={"message": str(message_id)},
        ) as response:
            buffer = ""
            async for chunk in response.aiter_text():
                buffer += chunk
                while "\n\n" in buffer:
                    block, buffer = buffer.split("\n\n", 1)
                    self.frames += parse_frames(block + "\n\n")
                if self.frames:
                    self._first.set()

    async def started(self) -> None:
        await asyncio.wait_for(self._first.wait(), WAIT)

    async def finished(self) -> list[Frame]:
        await asyncio.wait_for(self._task, WAIT)
        return self.frames
