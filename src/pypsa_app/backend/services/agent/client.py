"""HTTP client for the agent service."""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, cast

import httpx
from pydantic import ValidationError

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.services.agent.errors import DecisionError
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    # For typing only. The runtime object comes from `turn_spec.build_turn_request`,
    # and `agent.contract` is the one eager import surface.
    from agent.contract import TurnRequest


class AgentServiceError(DomainError):
    """Error communicating with the agent service."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail, status_code=status_code)


@dataclass
class TurnEvent:
    event: str
    data: dict[str, Any] = field(default_factory=dict)


async def _stream_local(request: "TurnRequest") -> AsyncIterator[TurnEvent]:
    """Drive the vendored agent loop in-process, event by event.

    Not through the agent's FastAPI app over an ASGI transport: httpx's
    ASGITransport collects the whole response body before returning it, so
    every event of the turn would land at once, after the model finished.
    """
    # Lazy so the agent package is only required when actually running local.
    # agent.loop is a sanctioned edge in the backend-imports-agent-via-contract
    # contract (pyproject.toml).
    from agent.loop import turn_events  # noqa: PLC0415

    async for event, data in turn_events(request):
        yield TurnEvent(event, data)


async def stream_turn(request: "TurnRequest") -> AsyncIterator[TurnEvent]:
    """Yield a turn's events as they arrive: in-process in local mode, else SSE
    over HTTP from the agent service."""
    if settings.is_local:
        async for event in _stream_local(request):
            yield event
        return
    url = f"{(settings.agent_service_url or '').rstrip('/')}/turns"
    timeout = httpx.Timeout(10.0, read=None)
    payload = request.model_dump(mode="json")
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


async def _request_title_local(payload: dict[str, Any]) -> str:
    """Drive the title generator in-process, the local-mode counterpart of
    `_stream_local` above."""
    # Lazy so the agent package is only required when actually running local.
    # Sanctioned backend->agent import, alongside this module's own agent.loop
    # import.
    from agent.title import TitleRequest, generate_title  # noqa: PLC0415

    try:
        request = TitleRequest.model_validate(payload)
    except ValidationError as e:
        raise AgentServiceError(502, f"Agent service error: {str(e)[:500]}") from e
    return await generate_title(request)


async def request_title(payload: dict[str, Any]) -> str:
    """Generate a session title, in-process in local mode, else POST to the
    agent service's `/titles` route. Same error mapping as
    `stream_turn`."""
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


async def _request_decision_local(payload: dict[str, Any]) -> dict[str, Any]:
    """Drive `decide` in-process, the local-mode counterpart of
    `_request_title_local` above."""
    # Lazy so the agent package is only required when actually running local.
    # Sanctioned backend->agent import, alongside agent.title.
    from agent import decide as decide_module  # noqa: PLC0415

    try:
        request = decide_module.DecisionRequest.model_validate(payload)
    except ValidationError as e:
        # Field locations only: pydantic's own text echoes `input_value`, which
        # for a `model` block is the api key.
        fields = sorted({".".join(str(p) for p in err["loc"]) for err in e.errors()})
        msg = f"Invalid decision request: bad fields {', '.join(fields)}"
        raise DecisionError(msg) from None
    try:
        response = await decide_module.decide(request)
    except decide_module.DecisionError as e:
        raise DecisionError(str(e)) from e
    return response.model_dump(mode="json")


async def request_decision(payload: dict[str, Any]) -> dict[str, Any]:
    """Answer a decision request, in-process in local mode, else POST to the
    agent service's `/decisions` route. Failures raise `DecisionError`."""
    if settings.is_local:
        return await _request_decision_local(payload)
    url = f"{(settings.agent_service_url or '').rstrip('/')}/decisions"
    timeout = httpx.Timeout(10.0, read=None)
    try:
        async with httpx.AsyncClient(timeout=timeout) as http_client:
            response = await http_client.post(url, json=payload)
    except httpx.HTTPError as e:
        msg = "Agent service request failed"
        raise DecisionError(msg) from e
    if response.status_code == HTTPStatus.UNPROCESSABLE_ENTITY:
        # FastAPI's 422 detail echoes each error's `input`, the api key included.
        msg = "Invalid decision request"
        raise DecisionError(msg)
    if response.status_code >= HTTPStatus.BAD_REQUEST:
        try:
            detail = str(response.json()["detail"])
        except (ValueError, KeyError, TypeError):
            detail = response.text
        msg = f"Agent service error: {detail[:500]}"
        raise DecisionError(msg)
    try:
        return cast("dict[str, Any]", response.json())
    except ValueError as e:
        msg = "Agent service sent a malformed response"
        raise DecisionError(msg) from e
