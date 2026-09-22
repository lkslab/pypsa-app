"""Correlation id contextvars, the request-id middleware, and their reach
into the catch-all error handler.
"""

import logging
import uuid
from pathlib import Path

import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.migrations import run_migrations
from pypsa_app.backend.observability.correlation import (
    REQUEST_ID_HEADER,
    bound,
    current_context,
)
from pypsa_app.backend.observability.metrics import build_registry
from pypsa_app.backend.services.runs.reconcile import ReconcileHealth
from tests.test_app_wiring import VERSION_PATH, build

_ACCESS_LOGGER = "pypsa_app.backend.observability.correlation"


@pytest.fixture(autouse=True)
def _isolated_database(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The version route reads the DB. A private, migrated sqlite file, so
    the test doesn't depend on whatever the real data directory holds."""
    monkeypatch.setattr(
        settings_module.settings,
        "database_url",
        f"sqlite:///{tmp_path}/correlation.db",
    )
    run_migrations()


def _access_records(
    caplog: pytest.LogCaptureFixture,
) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == _ACCESS_LOGGER]


def _client_with_boom() -> TestClient:
    """The wired app plus one route that always raises, for the 500 path."""
    app = build()
    router = APIRouter()

    @router.get("/__boom")
    def _boom() -> None:
        msg = "boom"
        raise RuntimeError(msg)

    app.include_router(router)
    # build() registers the SPA catch-all last whenever a frontend build is
    # present (as in CI); it would serve index.html for /__boom and mask the
    # 500 path. Move the just-added route ahead of it.
    app.router.routes.insert(0, app.router.routes.pop())
    return TestClient(app, raise_server_exceptions=False)


def test_a_response_carries_a_minted_32_char_hex_request_id_by_default() -> None:
    response = TestClient(build()).get("/health")

    request_id = response.headers[REQUEST_ID_HEADER]
    assert len(request_id) == 32
    assert uuid.UUID(hex=request_id)


def test_a_valid_incoming_request_id_is_echoed_back_unchanged() -> None:
    response = TestClient(build()).get(
        "/health", headers={REQUEST_ID_HEADER: "my-trace-id-123"}
    )

    assert response.headers[REQUEST_ID_HEADER] == "my-trace-id-123"


def test_an_oversized_incoming_request_id_is_replaced() -> None:
    oversized = "x" * 129
    response = TestClient(build()).get(
        "/health", headers={REQUEST_ID_HEADER: oversized}
    )

    request_id = response.headers[REQUEST_ID_HEADER]
    assert request_id != oversized
    assert len(request_id) == 32


def test_a_non_printable_incoming_request_id_is_replaced() -> None:
    response = TestClient(build()).get(
        "/health", headers={REQUEST_ID_HEADER: "\x01bad"}
    )

    request_id = response.headers[REQUEST_ID_HEADER]
    assert request_id != "\x01bad"
    assert len(request_id) == 32


def test_bound_sets_run_id_and_clears_it_after() -> None:
    assert "run_id" not in current_context()

    with bound(run_id=uuid.uuid4()):
        assert "run_id" in current_context()

    assert "run_id" not in current_context()


def test_the_catchall_500_body_includes_the_request_id() -> None:
    response = _client_with_boom().get("/__boom")

    assert response.status_code == 500
    body = response.json()
    assert body["detail"] == "An internal server error occurred"
    assert body["request_id"] == response.headers[REQUEST_ID_HEADER]


def test_a_request_emits_one_access_log_line_carrying_the_request_id(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)

    TestClient(build()).get(VERSION_PATH, headers={REQUEST_ID_HEADER: "acceptance-1"})

    records = _access_records(caplog)
    assert len(records) == 1
    record = records[0]
    assert record.method == "GET"
    assert record.path == VERSION_PATH
    assert record.status == 200
    assert record.request_id == "acceptance-1"


def test_health_and_metrics_produce_no_access_record(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    app = build()
    # Normally stashed by the lifespan; stashed directly here instead of
    # running it, same as test_metrics.py.
    app.state.metrics_registry = build_registry(ReconcileHealth())
    client = TestClient(app)

    client.get("/health")
    client.get("/metrics")

    assert _access_records(caplog) == []


def test_the_500_path_emits_no_access_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The catch-all handler already logs with the request id."""
    caplog.set_level(logging.INFO)

    _client_with_boom().get("/__boom")

    assert _access_records(caplog) == []
