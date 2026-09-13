"""A synchronous httpx transport that drives an ASGI app in-process.

`httpx.ASGITransport` is async-only; `HttpComputeBackend` (and anything else
under test here) talks through a plain sync `httpx.Client`. `SyncASGITransport`
bridges the two with one `asyncio.run` per request, so the launcher's real
FastAPI routes answer the client with no socket, and no long-lived event
loop, in between.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from fastapi import FastAPI


class SyncASGITransport(httpx.BaseTransport):
    """Wraps `httpx.ASGITransport` for a sync `httpx.Client`.

    `handle_async_request` hands back a response backed by an async byte
    stream, which a sync `httpx.Client` cannot read. The body is drained to
    bytes inside the same `asyncio.run` call, then rebuilt as a plain
    (sync) `httpx.Response`.
    """

    def __init__(self, app: FastAPI) -> None:
        self._transport = httpx.ASGITransport(app)

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        async def _call() -> tuple[httpx.Response, bytes]:
            response = await self._transport.handle_async_request(request)
            content = await response.aread()
            await response.aclose()
            return response, content

        response, content = asyncio.run(_call())
        return httpx.Response(
            status_code=response.status_code,
            headers=response.headers,
            content=content,
            extensions=response.extensions,
        )
