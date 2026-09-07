"""Correlation ids: contextvars, the request-id middleware, and their reach
into the catch-all error handler.
"""

import uuid

from fastapi import APIRouter
from fastapi.testclient import TestClient

from pypsa_app.backend.observability.correlation import (
    REQUEST_ID_HEADER,
    bound,
    current_context,
)
from tests.test_app_wiring import build


def _client_with_boom() -> TestClient:
    """The wired app plus one route that always raises, for the 500 path."""
    app = build()
    router = APIRouter()

    @router.get("/__boom")
    def _boom() -> None:
        msg = "boom"
        raise RuntimeError(msg)

    app.include_router(router)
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
