"""An in-process agent app for tests: the backend's agent endpoint is pointed at
`create_app(runtime=<unsafe-process runtime>)` over a stock `httpx.ASGITransport`.

Stock `ASGITransport` buffers the response body, which only affects live
streaming; that never goes over ASGI in production."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest_asyncio
from fastapi import FastAPI

from agent.main import create_app
from pypsa_app.backend.services.agent import endpoint
from runner.percall.runtime import ProcessRuntime


@asynccontextmanager
async def serving_agent() -> AsyncIterator[None]:
    """Enter the agent app's lifespan and route `endpoint.agent_client` at it."""
    app = create_app(runtime=ProcessRuntime())
    async with app.router.lifespan_context(app):
        endpoint.configure("http://agent", lambda: httpx.ASGITransport(app=app))
        try:
            yield
        finally:
            endpoint.reset()


@pytest_asyncio.fixture
async def agent_asgi() -> AsyncIterator[None]:
    async with serving_agent():
        yield


class AsgiLocalAgent:
    """Stands in for `LocalAgentProcess` on `app.state.local_agent`: the agent
    app served in-process, so a lifespan run never spawns a subprocess."""

    def __init__(self) -> None:
        self._serving = serving_agent()

    async def start(self) -> None:
        await self._serving.__aenter__()

    async def stop(self) -> None:
        await self._serving.__aexit__(None, None, None)


async def start_asgi_agent(app: FastAPI) -> None:
    agent = AsgiLocalAgent()
    app.state.local_agent = agent
    await agent.start()


async def stop_asgi_agent(app: FastAPI) -> None:
    agent = getattr(app.state, "local_agent", None)
    if agent is not None:
        await agent.stop()
        app.state.local_agent = None
