"""HTTP client for the agent service. Mirrors the Snakedispatch client shape."""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any

import httpx
from pydantic import ValidationError

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.settings import settings


class AgentServiceError(DomainError):
    """Error communicating with the agent service."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail, status_code=status_code)


@dataclass
class TurnEvent:
    event: str
    data: dict[str, Any] = field(default_factory=dict)


async def _stream_local(payload: dict[str, Any]) -> AsyncIterator[TurnEvent]:
    """Drive the vendored agent loop in-process, event by event.

    Not through the agent's FastAPI app over an ASGI transport: httpx's
    ASGITransport collects the whole response body before returning it, so
    every event of the turn would land at once, after the model finished.
    """
    # Lazy so the agent package is only required when actually running local.
    # agent.loop is a sanctioned edge in the backend-imports-agent-via-contract
    # contract (pyproject.toml), while TurnRequest comes through agent.contract,
    # the one eager import surface.
    from agent.contract import TurnRequest  # noqa: PLC0415
    from agent.loop import turn_events  # noqa: PLC0415

    try:
        request = TurnRequest.model_validate(payload)
    except ValidationError as e:
        raise AgentServiceError(502, f"Agent service error: {str(e)[:500]}") from e
    async for event, data in turn_events(request):
        yield TurnEvent(event, data)


async def stream_turn(payload: dict[str, Any]) -> AsyncIterator[TurnEvent]:
    """Yield a turn's events as they arrive: in-process in local mode, else SSE
    over HTTP from the agent service."""
    if settings.is_local:
        async for event in _stream_local(payload):
            yield event
        return
    url = f"{(settings.agent_service_url or '').rstrip('/')}/turns"
    timeout = httpx.Timeout(10.0, read=None)
    try:
        async with (
            httpx.AsyncClient(timeout=timeout) as client,
            client.stream("POST", url, json=payload) as response,
        ):
            if response.status_code >= HTTPStatus.BAD_REQUEST:
                await response.aread()
                raise AgentServiceError(
                    502, f"Agent service error: {response.text[:500]}"
                )
            event_name = ""
            data_lines: list[str] = []
            async for line in response.aiter_lines():
                if line.startswith("event:"):
                    event_name = line[len("event:") :].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[len("data:") :].strip())
                elif not line and event_name:
                    raw = "".join(data_lines) or "{}"
                    yield TurnEvent(event_name, json.loads(raw))
                    event_name = ""
                    data_lines = []
            if event_name:
                raw = "".join(data_lines) or "{}"
                yield TurnEvent(event_name, json.loads(raw))
    except httpx.ConnectError as e:
        raise AgentServiceError(503, "Agent service is unreachable") from e
    except httpx.TimeoutException as e:
        raise AgentServiceError(504, "Agent service request timed out") from e
