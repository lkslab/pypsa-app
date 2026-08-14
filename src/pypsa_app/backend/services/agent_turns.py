"""Run agent turns in the background and buffer their events for the browser.

The buffer decouples event production from the SSE connection. A page reload
resubscribes and replays, and a closed tab does not kill the turn. In-memory
is fine for the single API process. Redis streams can replace this for
multi-process deployments behind the same interface.
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from typing import Any

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentMessage
from pypsa_app.backend.services.agent_client import (
    AgentServiceError,
    TurnEvent,
    stream_turn,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.agent_token import mint_turn_token

logger = logging.getLogger(__name__)


class TurnBuffer:
    """Append-only event list with replay-then-tail subscription."""

    def __init__(self) -> None:
        self._events: list[TurnEvent] = []
        self._cond = asyncio.Condition()
        self._closed = False

    async def append(self, event: TurnEvent) -> None:
        async with self._cond:
            self._events.append(event)
            self._cond.notify_all()

    async def close(self) -> None:
        async with self._cond:
            self._closed = True
            self._cond.notify_all()

    async def subscribe(self) -> AsyncIterator[TurnEvent]:
        index = 0
        while True:
            async with self._cond:
                while index >= len(self._events) and not self._closed:
                    await self._cond.wait()
                if index >= len(self._events) and self._closed:
                    return
                event = self._events[index]
                index += 1
            yield event


_buffers: dict[uuid.UUID, TurnBuffer] = {}
_tasks: dict[uuid.UUID, asyncio.Task[None]] = {}


def get_buffer(message_id: uuid.UUID) -> TurnBuffer | None:
    return _buffers.get(message_id)


def cancel_turn(message_id: uuid.UUID) -> bool:
    task = _tasks.get(message_id)
    if task is None or task.done():
        return False
    task.cancel()
    return True


def start_turn(
    *,
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    user_id: uuid.UUID,
    history: list[dict[str, str]],
) -> None:
    """Spawn the background task streaming one turn from the agent service."""
    buffer = TurnBuffer()
    _buffers[message_id] = buffer
    task = asyncio.get_running_loop().create_task(
        _run_turn(
            session_id=session_id,
            message_id=message_id,
            user_id=user_id,
            history=history,
            buffer=buffer,
        )
    )
    _tasks[message_id] = task


def _build_payload(
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    user_id: uuid.UUID,
    history: list[dict[str, str]],
) -> dict[str, Any]:
    return {
        "session_id": str(session_id),
        "messages": history,
        "model": {
            "provider": settings.agent_llm_provider,
            "model": settings.agent_llm_model,
            "api_key": settings.agent_llm_api_key,
            "base_url": settings.agent_llm_base_url,
        },
        "app": {
            "base_url": settings.agent_app_url or settings.base_url,
            "turn_token": mint_turn_token(user_id, message_id),
        },
    }


class _PartsAccumulator:
    """Fold the event stream into the parts blob one message stores."""

    def __init__(self) -> None:
        self.parts: list[dict[str, Any]] = []
        self.input_tokens: int | None = None
        self.output_tokens: int | None = None
        self.status = "complete"

    def take(self, event: TurnEvent) -> None:
        if event.event == "text-delta":
            if self.parts and self.parts[-1]["type"] == "text":
                self.parts[-1]["text"] += event.data.get("delta", "")
            else:
                self.parts.append({"type": "text", "text": event.data.get("delta", "")})
        elif event.event == "tool-call":
            self.parts.append(
                {
                    "type": "tool-call",
                    "id": event.data.get("id", ""),
                    "name": event.data.get("name", ""),
                    "args": event.data.get("args", {}),
                    "summary": "",
                }
            )
        elif event.event == "tool-result":
            for part in self.parts:
                if part["type"] == "tool-call" and part["id"] == event.data.get("id"):
                    part["summary"] = event.data.get("summary", "")
        elif event.event == "report-created":
            self.parts.append(
                {
                    "type": "report-ref",
                    "report_id": event.data.get("report_id", ""),
                    "name": event.data.get("name", ""),
                }
            )
        elif event.event == "usage":
            self.input_tokens = event.data.get("input_tokens")
            self.output_tokens = event.data.get("output_tokens")
        elif event.event == "error":
            self.status = "error"


async def _run_turn(
    *,
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    user_id: uuid.UUID,
    history: list[dict[str, str]],
    buffer: TurnBuffer,
) -> None:
    acc = _PartsAccumulator()
    payload = _build_payload(session_id, message_id, user_id, history)
    saw_done = False
    cancelled = False
    try:
        async with asyncio.timeout(settings.agent_turn_timeout):
            async for event in stream_turn(payload):
                acc.take(event)
                if event.event == "done":
                    saw_done = True
                await buffer.append(event)
    except asyncio.CancelledError:
        # Drop the task from the registry before the next await so a
        # concurrent cancel_turn() call can no longer re-cancel us mid-cleanup.
        _tasks.pop(message_id, None)
        cancelled = True
        acc.status = "cancelled"
        await buffer.append(
            TurnEvent("error", {"kind": "cancelled", "message": "Turn cancelled"})
        )
    except TimeoutError:
        _tasks.pop(message_id, None)
        acc.status = "error"
        await buffer.append(
            TurnEvent("error", {"kind": "timeout", "message": "Turn timed out"})
        )
    except AgentServiceError as e:
        _tasks.pop(message_id, None)
        acc.status = "error"
        await buffer.append(
            TurnEvent("error", {"kind": "service", "message": e.detail})
        )
    except Exception:
        _tasks.pop(message_id, None)
        logger.exception("Agent turn failed", extra={"message_id": str(message_id)})
        acc.status = "error"
        await buffer.append(
            TurnEvent("error", {"kind": "internal", "message": "Turn failed"})
        )
    finally:
        _tasks.pop(message_id, None)
        try:
            # Upstream already emits its own terminal done on the happy path.
            # Only synthesize one if the stream ended without it.
            if not saw_done:
                await buffer.append(TurnEvent("done", {}))
            await buffer.close()
            try:
                _persist(message_id, acc)
            except Exception:
                logger.exception(
                    "Failed to persist agent turn",
                    extra={"message_id": str(message_id)},
                )
        finally:
            _buffers.pop(message_id, None)
    if cancelled:
        raise asyncio.CancelledError


def _persist(message_id: uuid.UUID, acc: _PartsAccumulator) -> None:
    with new_session() as db:
        message = db.get(AgentMessage, message_id)
        if message is None:
            return
        message.parts = {"version": 1, "parts": acc.parts}
        message.status = acc.status
        message.input_tokens = acc.input_tokens
        message.output_tokens = acc.output_tokens
        db.commit()
