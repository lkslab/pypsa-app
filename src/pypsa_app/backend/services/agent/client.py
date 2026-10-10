"""HTTP client for the agent service."""

from http import HTTPStatus
from typing import TYPE_CHECKING

import httpx

from pypsa_app.backend.services.agent import endpoint
from pypsa_app.backend.services.agent.errors import AgentServiceError

if TYPE_CHECKING:
    # For typing only: the runtime object comes from `turn_spec.build_turn_request`.
    from agent_contract.schemas import TurnRequest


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
