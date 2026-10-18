"""Where the backend reaches the agent service.

`configure` points the backend at an agent (a spawned local subprocess, or an
in-process ASGI app in tests); unconfigured, `settings.agent_service_url` is
the fallback. `agent_client` hands out a client with a fresh transport each
time, so closing one never closes a shared pool.
"""

from collections.abc import Callable

import httpx

from pypsa_app.backend.observability.health import (
    CLIENT_TIMEOUT,
    Check,
    healthy,
    unhealthy,
)
from pypsa_app.backend.services.agent.errors import AgentServiceError
from pypsa_app.backend.settings import settings

_base_url: str | None = None
_transport_factory: Callable[[], httpx.AsyncBaseTransport] | None = None


def configure(
    base_url: str,
    transport_factory: Callable[[], httpx.AsyncBaseTransport] | None = None,
) -> None:
    """Point the backend at the agent at `base_url`, with an optional transport."""
    global _base_url, _transport_factory  # noqa: PLW0603 module-level endpoint state
    _base_url = base_url
    _transport_factory = transport_factory


def reset() -> None:
    """Forget the configured endpoint, back to the settings fallback."""
    global _base_url, _transport_factory  # noqa: PLW0603 module-level endpoint state
    _base_url = None
    _transport_factory = None


def is_configured() -> bool:
    """Whether `configure` has been called."""
    return _base_url is not None


def agent_client(timeout: httpx.Timeout) -> httpx.AsyncClient:
    """A client for the agent service, raising 503 when no endpoint is known."""
    base_url = _base_url or settings.agent_service_url
    if not base_url:
        raise AgentServiceError(503, "Agent service is not running")
    transport = _transport_factory() if _transport_factory is not None else None
    return httpx.AsyncClient(
        base_url=base_url.rstrip("/"), timeout=timeout, transport=transport
    )


class AgentProbe:
    """The assistant service, healthy once its `/health` reports ok."""

    name = "agent"

    async def check(self) -> Check:
        try:
            async with agent_client(httpx.Timeout(CLIENT_TIMEOUT)) as client:
                response = await client.get("/health")
        except (httpx.HTTPError, AgentServiceError):
            return unhealthy("agent service unreachable")
        if not response.is_success:
            return unhealthy("agent service unreachable")
        try:
            ok = response.json().get("status") == "ok"
        except (ValueError, AttributeError):
            ok = False
        if not ok:
            return unhealthy("agent service health payload is not understood")
        return healthy()
