"""The exec-host app served in-process over ASGI.

`exec_host_over_asgi` reaches it through the typed `ExecHostClient`,
`exec_host_http` through a raw `httpx.AsyncClient` for wire-level cases.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Literal

import httpx

from runner.backend import ShellBackend
from runner.calls.runtime import CallSurface, ProcessRuntime, Runtime, RuntimeHealth
from runner.config import RunnerConfig
from runner.envstore import DisabledEnvs
from runner.exechost.app import create_app
from runner.exechost.client import ExecHostClient
from runner.exechost.settings import ExecHostSettings
from runner.transports.process import ProcessTransport
from tests.support.fakes.transport import FakeTransport

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from pathlib import Path

    from fastapi import FastAPI

    from runner.calls.runtime import ExecRuntime
    from runner.protocols import JobSurface

DEFAULT_SECRET = "conformance-secret-0000"
DEFAULT_AUTH = {"Authorization": f"Bearer {DEFAULT_SECRET}"}


def host_shell() -> ShellBackend:
    """The job surface of an `unsafe-process` exec host."""
    return ShellBackend(
        ProcessTransport(10.0), RunnerConfig(local_runtime="unsafe-process")
    )


class ExecutorRuntime(ProcessRuntime):
    """An `unsafe-process` runtime serving the given executor."""

    name: Runtime = "unsafe-process"

    def __init__(self, executor: object) -> None:
        self._surface = CallSurface(
            executor=executor,  # type: ignore[arg-type]
            envs=DisabledEnvs(),
        )

    def health(self) -> RuntimeHealth:
        return RuntimeHealth(runtime="unsafe-process")

    def surface(self) -> CallSurface:
        return self._surface


def _buffered(app: FastAPI) -> httpx.AsyncBaseTransport:
    return httpx.ASGITransport(app=app)


def exec_host_settings(
    tmp_path: Path,
    *,
    runtime: Literal["unsafe-process", "microvm"] = "unsafe-process",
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
    """A started client over the app on a streaming wire."""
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
            await client.stop()


@asynccontextmanager
async def exec_host_http(
    shell: JobSurface | None = None,
    runtime: ExecRuntime | None = None,
    *,
    projects_root: Path,
    headers: dict[str, str] | None = None,
) -> AsyncIterator[httpx.AsyncClient]:
    """A raw client over the app confined to `projects_root`.

    The shell defaults to a `ShellBackend` over `FakeTransport(live_on_spawn=True)`,
    the runtime to a `ProcessRuntime`, the headers to a valid bearer token.
    """
    app = create_app(
        exec_host_settings(projects_root),
        shell=shell
        or ShellBackend(
            FakeTransport(live_on_spawn=True),
            RunnerConfig(local_runtime="unsafe-process"),
        ),
        runtime=runtime or ProcessRuntime(),
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://exec-host",
            headers=DEFAULT_AUTH if headers is None else headers,
        ) as http,
    ):
        yield http
