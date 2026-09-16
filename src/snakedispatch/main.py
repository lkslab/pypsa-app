"""The launcher's ASGI app, a small standalone FastAPI service.

There is no in-memory job store, no background loop and nothing to restore
on startup. The lifespan's whole job is to build the one `ShellBackend`
every route reaches through `deps.get_backend`. `create_app` takes an
optional `LauncherConfig` so a test can hand it one built for a temporary git
checkout and a fake `pixi`. A real deployment builds one from
`SNAKEDISPATCH_*` env vars (and an optional YAML file) via `load_config` at
startup, not at import time.
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from fastapi import FastAPI

from snakedispatch.backend import build_backend
from snakedispatch.config import LauncherConfig, load_config
from snakedispatch.routes import router

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

logger = logging.getLogger(__name__)


def create_app(config: LauncherConfig | None = None) -> FastAPI:
    """Assemble the launcher's ASGI app.

    `config` is resolved once, when the lifespan starts, via `load_config()`
    when none was passed in.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        resolved = config if config is not None else load_config()
        backend = build_backend(resolved)
        # The microVM transport resolves and boot-probes its guest image
        # here, and reconciles any sandbox left over from a previous process;
        # any failure propagates out of this call, refusing to boot. Every
        # other transport's start() is a no-op.
        await backend.start()
        app.state.launcher = backend
        health = await backend.health()
        logger.info(
            "Snakedispatch launcher started",
            extra={
                "transport": resolved.transport,
                "runtime": resolved.local_runtime,
                "image_digest": health.image_digest,
            },
        )
        try:
            yield
        finally:
            await backend.stop()

    app = FastAPI(title="Snakedispatch launcher", lifespan=lifespan)
    app.include_router(router)
    return app


app = create_app()
