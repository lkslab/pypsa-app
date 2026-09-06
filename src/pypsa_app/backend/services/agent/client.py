"""HTTP client for the agent service. Mirrors the Snakedispatch client shape."""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any

import httpx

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


def _client_and_url(timeout: httpx.Timeout) -> tuple[httpx.AsyncClient, str]:
    """The transport for the current mode. Local drives the agent app in-process."""
    if settings.is_local:
        # Lazy so the agent package is only required when actually running local.
        # Sanctioned backend->agent import (2nd, alongside referee/citations.py).
        import agent.main  # noqa: PLC0415

        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=agent.main.app),
            base_url="http://agent.local",
            timeout=timeout,
        )
        return client, "/turns"
    url = f"{(settings.agent_service_url or '').rstrip('/')}/turns"
    return httpx.AsyncClient(timeout=timeout), url


async def stream_turn(payload: dict[str, Any]) -> AsyncIterator[TurnEvent]:
    """POST a turn and yield its SSE events as they arrive."""
    timeout = httpx.Timeout(10.0, read=None)
    client, url = _client_and_url(timeout)
    try:
        async with (
            client,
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
