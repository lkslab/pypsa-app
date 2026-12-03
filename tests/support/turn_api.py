"""Shared plumbing for the turn tests that drive the api over HTTP."""

import asyncio
import contextlib
import json
import uuid
from collections.abc import Callable
from typing import Any

import httpx
from fastapi import FastAPI

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentMessage, AgentSession, MessageStatus
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent.session_log import ZERO_ID, SessionLog
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.support.agent_llm import seed_agent_models
from tests.support.streaming_asgi import StreamingASGITransport
from tests.support.users import add_project, admin_user

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
WAIT = 10
OPEN = {"queued", "streaming"}

Frame = tuple[str | None, str, dict[str, Any]]


def make_ready() -> None:
    """Store a usable assistant connection and one enabled model."""
    with new_session() as db:
        runtime_settings.write(db, {"agent_llm_api_key": "sk-test"}, actor="test")
        seed_agent_models(db, "m1")


def new_chat_session(
    name: str | None = None, *, name_is_default: bool = False
) -> uuid.UUID:
    """A session of the admin's in a fresh project, default-named unless ``name``.

    With ``name_is_default`` the project still awaits its generated name."""
    with new_session() as db:
        user = admin_user(db)
        project = add_project(db, user)
        project.name_is_default = name_is_default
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
        seq: str | None = None
        event = ""
        data = "{}"
        for line in block.splitlines():
            if line.startswith("id:"):
                seq = line[3:].strip()
            elif line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data = line[5:].strip()
        if event:
            frames.append((seq, event, json.loads(data)))
    return frames


def subject_of(data: dict[str, Any]) -> str | None:
    """The message id a frame is about: a delta's ``message_id`` or a row's ``id``."""
    return data.get("message_id", data.get("message", {}).get("id"))


def about_message(frames: list[Frame], message_id: uuid.UUID) -> list[Frame]:
    """The frames whose subject is ``message_id``: its deltas, parts and row."""
    subject = str(message_id)
    return [
        (seq, event, data) for seq, event, data in frames if subject_of(data) == subject
    ]


async def read_log_frames(log: SessionLog, session_id: uuid.UUID) -> list[Frame]:
    """Every frame the session's in-process log holds, oldest first."""
    entries = await log.read_after(session_id, ZERO_ID)
    return [(e.id, e.event, json.loads(e.data)) for e in entries]


async def post_message(
    client: httpx.AsyncClient, session_id: uuid.UUID, content: str = "hi"
) -> uuid.UUID:
    response = await client.post(
        f"{AGENT_PREFIX}/sessions/{session_id}/messages", json={"content": content}
    )
    assert response.status_code == 200, response.text
    return uuid.UUID(response.json()["message_id"])


class Tail:
    """An SSE client on a session's ``/stream``, collecting frames as they arrive.

    ``started`` returns once the response headers are in, so the test knows the
    viewer is attached before it moves the turn on. ``finished`` returns every
    frame once ``until`` says so, then closes the stream.
    """

    def __init__(self, client: httpx.AsyncClient, session_id: uuid.UUID) -> None:
        self.frames: list[Frame] = []
        self._attached = asyncio.Event()
        self._task = asyncio.create_task(self._run(client, session_id))

    async def _run(self, client: httpx.AsyncClient, session_id: uuid.UUID) -> None:
        async with client.stream(
            "GET", f"{AGENT_PREFIX}/sessions/{session_id}/stream"
        ) as response:
            assert response.status_code == 200
            self._attached.set()
            buffer = ""
            async for chunk in response.aiter_text():
                buffer += chunk
                while "\n\n" in buffer:
                    block, buffer = buffer.split("\n\n", 1)
                    self.frames += parse_frames(block + "\n\n")

    async def started(self) -> None:
        await asyncio.wait_for(self._attached.wait(), WAIT)

    async def until(self, done: Callable[[list[Frame]], bool]) -> list[Frame]:
        """Wait until ``done(frames)`` holds, then close the stream."""
        try:
            async with asyncio.timeout(WAIT):
                while not done(self.frames):
                    if self._task.done():
                        self._task.result()
                    await asyncio.sleep(0.02)
        finally:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        return self.frames

    async def settled(self) -> list[Frame]:
        """Every frame up to and including a settled reply's ``message`` frame."""
        return await self.until(
            lambda frames: any(
                event == "message"
                and data["message"]["role"] == "assistant"
                and data["message"]["status"] not in OPEN
                for _, event, data in frames
            )
        )
