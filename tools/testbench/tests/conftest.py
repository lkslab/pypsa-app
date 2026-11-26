"""Shared fixtures: env isolation, and the testbench_app ASGI-over-FakeApp harness."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING

import httpx
import pytest

from testbench.api import create_app
from testbench.client import AppClient
from testbench.config import BenchConfig
from testbench.store import SpanStore
from tests.fake_app import FakeApp

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from fastapi import FastAPI

_ENV_PREFIXES = ("TESTBENCH_", "OTEL_EXPORTER_OTLP_")


@pytest.fixture(autouse=True)
def _clear_testbench_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts clean: no leaked TESTBENCH_/OTEL_EXPORTER_OTLP_* env vars."""
    for key in list(os.environ):
        if key.startswith(_ENV_PREFIXES):
            monkeypatch.delenv(key, raising=False)


@pytest.fixture
async def testbench_app(
    tmp_path: Path,
) -> AsyncIterator[tuple[FastAPI, httpx.AsyncClient, FakeApp]]:
    """A testbench app wired to an in-memory store and a FakeApp, over ASGITransport.

    ASGITransport never runs the lifespan, so `create_app` is handed both
    objects up front - this fixture is that seam.
    """
    config = BenchConfig(results_dir=tmp_path)
    store = SpanStore(Path(":memory:"))
    fake = FakeApp()
    async with AppClient(config, transport=fake.transport) as client:
        app = create_app(config, store=store, client=client)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://test"
        ) as http_client:
            yield app, http_client, fake
    store.close()
