"""An in-process agent app for tests: the backend's agent endpoint is pointed at
`create_app(runtime=<unsafe-process runtime>)` over a stock `httpx.ASGITransport`.

Stock `ASGITransport` buffers the response body, which only affects live
streaming; that never goes over ASGI in production."""

from collections.abc import AsyncIterator

import httpx
import pytest_asyncio

from agent.main import create_app
from pypsa_app.backend.services.agent import endpoint
from runner.percall.runtime import ProcessRuntime


@pytest_asyncio.fixture
async def agent_asgi() -> AsyncIterator[None]:
    """Enter the agent app's lifespan and route `endpoint.agent_client` at it."""
    app = create_app(runtime=ProcessRuntime())
    async with app.router.lifespan_context(app):
        endpoint.configure("http://agent", lambda: httpx.ASGITransport(app=app))
        try:
            yield
        finally:
            endpoint.reset()
