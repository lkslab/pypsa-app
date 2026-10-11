"""The backend's client of runner's per-call execution shape.

Report-cell runs execute through `runner.percall`, over HTTP
against the execution host: the agent (a spawned subprocess in local mode, the
agent service container, which holds `/dev/kvm`, in server mode), reached
through `endpoint.agent_client`. Failures raise `ExecutionHostError`.
"""

import json
from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import httpx

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.services.agent import endpoint
from pypsa_app.backend.services.agent.errors import AgentServiceError
from runner.percall.cell_run import CellRunRequest

_TIMEOUT = httpx.Timeout(10.0, read=None)


class ExecutionHostError(DomainError):
    """Error reaching or running on the execution host."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail, status_code=status_code)


def _client() -> httpx.AsyncClient:
    try:
        return endpoint.agent_client(_TIMEOUT)
    except AgentServiceError as e:
        raise ExecutionHostError(e.status_code, "Execution host is unreachable") from e


def _raise_for_status(response: httpx.Response) -> None:
    """Raise for an error status, keeping a 503's detail and mapping the rest to 502."""
    if response.status_code < HTTPStatus.BAD_REQUEST:
        return
    if response.status_code == HTTPStatus.SERVICE_UNAVAILABLE:
        try:
            detail = str(response.json()["detail"])
        except (ValueError, KeyError, TypeError):
            detail = response.text
        raise ExecutionHostError(503, detail[:500])
    raise ExecutionHostError(502, f"Execution host error: {response.text[:500]}")


async def stream_cell_run(request: CellRunRequest) -> AsyncIterator[dict[str, Any]]:
    """Run one report's cells on the execution host, streaming events."""
    try:
        async with (
            _client() as client,
            client.stream(
                "POST", "/cells/run", json=request.model_dump(mode="json")
            ) as response,
        ):
            if response.status_code >= HTTPStatus.BAD_REQUEST:
                await response.aread()
                _raise_for_status(response)
            async for line in response.aiter_lines():
                if line:
                    yield json.loads(line)
    except httpx.ConnectError as e:
        raise ExecutionHostError(503, "Execution host is unreachable") from e
    except httpx.TimeoutException as e:
        raise ExecutionHostError(504, "Execution host request timed out") from e
    except httpx.TransportError as e:
        raise ExecutionHostError(502, "Execution host connection dropped") from e
    except json.JSONDecodeError as e:
        raise ExecutionHostError(502, "Execution host sent a malformed line") from e
