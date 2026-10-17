"""The exec-host app served in-process, reached by an `ExecHostClient` over ASGI."""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Literal

import httpx

from runner.exechost.app import create_app
from runner.exechost.client import ExecHostClient
from runner.exechost.settings import ExecHostSettings

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from pathlib import Path

    from fastapi import FastAPI

    from runner.percall.runtime import ExecRuntime
    from runner.protocols import JobSurface

DEFAULT_SECRET = "conformance-secret-0000"


def _buffered(app: FastAPI) -> httpx.AsyncBaseTransport:
    return httpx.ASGITransport(app=app)


def exec_host_settings(
    tmp_path: Path,
    *,
    runtime: Literal["disabled", "unsafe-process", "microvm"] = "unsafe-process",
    secret: str = DEFAULT_SECRET,
) -> ExecHostSettings:
    """Host settings confining the app to `tmp_path` as its projects root."""
    return ExecHostSettings(
        secret=secret, projects_root=str(tmp_path), EXEC_RUNTIME=runtime
    )


@asynccontextmanager
async def exec_host_over_asgi(
    shell: JobSurface,
    runtime: ExecRuntime,
    settings: ExecHostSettings,
    *,
    transport: Callable[[FastAPI], httpx.AsyncBaseTransport] | None = None,
) -> AsyncIterator[ExecHostClient]:
    """A started client over the app, whose lifespan is entered for the block.

    `transport` builds the wire from the app, for a test that needs streamed
    bodies and client disconnects (stock `ASGITransport` buffers).
    """
    app = create_app(settings, shell=shell, runtime=runtime)
    async with app.router.lifespan_context(app):
        client = ExecHostClient(
            "http://exec-host",
            settings.secret,
            transport=(transport or _buffered)(app),
        )
        try:
            await client.start()
            yield client
        finally:
            await client.aclose()
