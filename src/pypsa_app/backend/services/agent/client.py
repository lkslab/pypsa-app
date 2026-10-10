"""HTTP client for the agent service."""

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, cast

import httpx

from pypsa_app.backend.services.agent import endpoint
from pypsa_app.backend.services.agent.errors import AgentServiceError, DecisionError

if TYPE_CHECKING:
    # For typing only: the runtime object comes from `turn_spec.build_turn_request`.
    from agent_contract.schemas import TurnRequest


@dataclass
class TurnEvent:
    event: str
    data: dict[str, Any] = field(default_factory=dict)


async def stream_turn(request: "TurnRequest") -> AsyncIterator[TurnEvent]:
    """Yield a turn's events as the agent streams them."""
    timeout = httpx.Timeout(10.0, read=None)
    payload = request.model_dump(mode="json")
    try:
        async with (
            endpoint.agent_client(timeout) as client,
            client.stream("POST", "/turns", json=payload) as response,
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


async def start_agent_turn(request: "TurnRequest") -> None:
    """Hand a turn to the agent, which runs it detached and pushes its events back.

    The agent answers 202 once the job is launched; anything else is an error.
    """
    timeout = httpx.Timeout(10.0)
    try:
        async with endpoint.agent_client(timeout) as client:
            response = await client.post("/turns", json=request.model_dump(mode="json"))
    except httpx.ConnectError as e:
        raise AgentServiceError(503, "Agent service is unreachable") from e
    except httpx.TimeoutException as e:
        raise AgentServiceError(504, "Agent service request timed out") from e
    except httpx.TransportError as e:
        raise AgentServiceError(503, "Agent service is unreachable") from e
    if response.status_code != HTTPStatus.ACCEPTED:
        raise AgentServiceError(502, f"Agent service error: {response.text[:500]}")


async def request_title(payload: dict[str, Any]) -> str:
    """Generate a session title through the agent's `/titles` route."""
    timeout = httpx.Timeout(10.0, read=None)
    try:
        async with endpoint.agent_client(timeout) as http_client:
            response = await http_client.post("/titles", json=payload)
        if response.status_code >= HTTPStatus.BAD_REQUEST:
            raise AgentServiceError(502, f"Agent service error: {response.text[:500]}")
        return cast("str", response.json()["title"])
    except httpx.ConnectError as e:
        raise AgentServiceError(503, "Agent service is unreachable") from e
    except httpx.TimeoutException as e:
        raise AgentServiceError(504, "Agent service request timed out") from e


async def request_decision(payload: dict[str, Any]) -> dict[str, Any]:
    """Answer a decision request through the agent's `/decisions` route."""
    timeout = httpx.Timeout(10.0, read=None)
    try:
        async with endpoint.agent_client(timeout) as http_client:
            response = await http_client.post("/decisions", json=payload)
    except (AgentServiceError, httpx.HTTPError) as e:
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
