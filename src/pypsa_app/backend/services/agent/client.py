"""HTTP client for the agent service. Mirrors the Snakedispatch client shape."""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any, cast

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


async def _run_figure_local(payload: dict[str, Any]) -> dict[str, Any]:
    """Drive the figure-script runner in-process, the local-mode counterpart
    of `_stream_local` above."""
    # Lazy so the agent package is only required when actually running local.
    # Sanctioned backend->agent import, alongside this module's own agent.loop
    # import.
    from agent.executor import LocalExecutor  # noqa: PLC0415
    from agent.figure_run import FigureRunRequest as _FigureRunRequest  # noqa: PLC0415
    from agent.figure_run import run_figure_script as _run_script  # noqa: PLC0415

    try:
        request = _FigureRunRequest.model_validate(payload)
    except ValidationError as e:
        raise AgentServiceError(502, f"Agent service error: {str(e)[:500]}") from e
    result = await _run_script(
        LocalExecutor(),
        script=request.script,
        exec_config=request.exec,
        project=request.project,
    )
    return result.model_dump(mode="json")


async def run_figure_script(payload: dict[str, Any]) -> dict[str, Any]:
    """Run one figure script, shared by the create/regenerate figure tools
    and the human pill's regenerate flow: in-process in local mode, else POST
    to the agent service's `/figures/run` route. Same error mapping as
    `stream_turn`."""
    if settings.is_local:
        return await _run_figure_local(payload)
    url = f"{(settings.agent_service_url or '').rstrip('/')}/figures/run"
    timeout = httpx.Timeout(10.0, read=None)
    try:
        async with httpx.AsyncClient(timeout=timeout) as http_client:
            response = await http_client.post(url, json=payload)
        if response.status_code >= HTTPStatus.BAD_REQUEST:
            raise AgentServiceError(502, f"Agent service error: {response.text[:500]}")
        return cast("dict[str, Any]", response.json())
    except httpx.ConnectError as e:
        raise AgentServiceError(503, "Agent service is unreachable") from e
    except httpx.TimeoutException as e:
        raise AgentServiceError(504, "Agent service request timed out") from e


async def _request_title_local(payload: dict[str, Any]) -> str:
    """Drive the title generator in-process, the local-mode counterpart of
    `_run_figure_local` above."""
    # Lazy so the agent package is only required when actually running local.
    # Sanctioned backend->agent import, alongside this module's own agent.loop
    # and agent.figure_run imports.
    from agent.title import TitleRequest, generate_title  # noqa: PLC0415

    try:
        request = TitleRequest.model_validate(payload)
    except ValidationError as e:
        raise AgentServiceError(502, f"Agent service error: {str(e)[:500]}") from e
    return await generate_title(request)


async def request_title(payload: dict[str, Any]) -> str:
    """Generate a session title: in-process in local mode, else POST to the
    agent service's `/titles` route. Same error mapping as
    `run_figure_script`."""
    if settings.is_local:
        return await _request_title_local(payload)
    url = f"{(settings.agent_service_url or '').rstrip('/')}/titles"
    timeout = httpx.Timeout(10.0, read=None)
    try:
        async with httpx.AsyncClient(timeout=timeout) as http_client:
            response = await http_client.post(url, json=payload)
        if response.status_code >= HTTPStatus.BAD_REQUEST:
            raise AgentServiceError(502, f"Agent service error: {response.text[:500]}")
        return cast("str", response.json()["title"])
    except httpx.ConnectError as e:
        raise AgentServiceError(503, "Agent service is unreachable") from e
    except httpx.TimeoutException as e:
        raise AgentServiceError(504, "Agent service request timed out") from e
