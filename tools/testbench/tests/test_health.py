"""Tests for the proxy's health route."""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
from pydantic import SecretStr

if TYPE_CHECKING:
    from fastapi import FastAPI

    from tests.fake_app import FakeApp


async def test_healthz_returns_ok(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app

    response = await http_client.get("/healthz")

    assert response.status_code == httpx.codes.OK
    assert response.json() == {"status": "ok"}


async def test_healthz_skips_the_receiver_token(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    app.state.config.receiver_token = SecretStr("s3cret")

    response = await http_client.get("/healthz")

    assert response.status_code == httpx.codes.OK


async def test_healthz_returns_503_when_the_store_fails(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    app.state.store.close()

    response = await http_client.get("/healthz")

    assert response.status_code == httpx.codes.SERVICE_UNAVAILABLE
