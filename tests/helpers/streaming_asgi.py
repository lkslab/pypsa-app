"""A streaming ASGI transport for in-process apps, and an in-process exec host.

Stock `httpx.ASGITransport` buffers the whole body, so streams arrive in one burst
and a client disconnect never reaches the app.
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI

from runner.exechost.client import RemoteRuntime
from runner.percall.runtime import ProcessRuntime
from tests.helpers.exec_host_asgi import (
    exec_host_over_asgi,
    exec_host_settings,
    host_shell,
)


class _Body(httpx.AsyncByteStream):
    def __init__(
        self,
        queue: "asyncio.Queue[bytes | BaseException | None]",
        task: "asyncio.Task[None]",
        disconnected: asyncio.Event,
    ) -> None:
        self._queue = queue
        self._task = task
        self._disconnected = disconnected

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while True:
            item = await self._queue.get()
            if item is None:
                return
            if isinstance(item, BaseException):
                raise item
            yield item

    async def aclose(self) -> None:
        self._disconnected.set()
        if not self._task.done():
            current = asyncio.current_task()
            cancelling = current.cancelling() if current is not None else 0
            try:
                await asyncio.wait_for(asyncio.shield(self._task), timeout=2)
            except TimeoutError:
                self._task.cancel()
            except asyncio.CancelledError:
                # Swallow only the app task's cancellation, not the consumer's.
                if current is not None and current.cancelling() > cancelling:
                    self._task.cancel()
                    raise
                self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await self._task


class StreamingASGITransport(httpx.AsyncBaseTransport):
    """Runs `app` as a task per request and streams its body chunk by chunk."""

    def __init__(self, app: FastAPI) -> None:
        self._app = app

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = await request.aread()
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": request.method,
            "scheme": request.url.scheme,
            "path": request.url.path,
            "raw_path": request.url.raw_path.split(b"?")[0],
            "query_string": request.url.query,
            "root_path": "",
            "headers": [(k.lower(), v) for k, v in request.headers.raw],
            "client": ("127.0.0.1", 0),
            "server": (request.url.host, request.url.port or 80),
        }
        queue: asyncio.Queue[bytes | BaseException | None] = asyncio.Queue()
        started: asyncio.Future[tuple[int, list[tuple[bytes, bytes]]]] = (
            asyncio.get_running_loop().create_future()
        )
        disconnected = asyncio.Event()
        sent_body = False

        async def receive() -> dict[str, Any]:
            nonlocal sent_body
            if not sent_body:
                sent_body = True
                return {"type": "http.request", "body": body, "more_body": False}
            await disconnected.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                started.set_result((message["status"], message["headers"]))
            elif message["type"] == "http.response.body":
                if message.get("body"):
                    queue.put_nowait(message["body"])

        async def run() -> None:
            try:
                await self._app(scope, receive, send)  # type: ignore[arg-type]
            except BaseException as exc:
                if not started.done():
                    started.set_exception(exc)
                else:
                    queue.put_nowait(exc)
                if isinstance(exc, asyncio.CancelledError):
                    raise
            finally:
                if not started.done():
                    started.set_exception(
                        RuntimeError("ASGI app returned without starting a response")
                    )
                queue.put_nowait(None)

        task = asyncio.create_task(run())
        try:
            status, headers = await started
        except BaseException:
            # Nothing owns the app task before the response begins, so stop it here.
            disconnected.set()
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
            raise
        return httpx.Response(
            status, headers=headers, stream=_Body(queue, task, disconnected)
        )


@asynccontextmanager
async def exec_host_runtime(projects_root: Path) -> AsyncIterator[RemoteRuntime]:
    """A started `RemoteRuntime` over an in-process exec-host app on `projects_root`."""
    async with exec_host_over_asgi(
        host_shell(), ProcessRuntime(), exec_host_settings(projects_root)
    ) as client:
        runtime = RemoteRuntime(client)
        await runtime.start()
        try:
            yield runtime
        finally:
            await runtime.stop()
