"""API responses are never stored by a shared cache unless a route says otherwise.

A CDN such as Cloudflare caches by URL extension, so without this a `.csv` from
an authenticated route is replayed to anyone who requests the same URL.
"""

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

API_PREFIX = "/api/"
NO_STORE = "private, no-store"


class NoStoreMiddleware:
    """Pure ASGI, so error responses and streams are covered too."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith(API_PREFIX):
            await self.app(scope, receive, send)
            return

        async def send_no_store(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).setdefault("cache-control", NO_STORE)
            await send(message)

        await self.app(scope, receive, send_no_store)
