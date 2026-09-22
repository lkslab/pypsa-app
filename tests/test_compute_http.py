"""HTTP-boundary tests for `HttpComputeBackend`, the launcher's six-route client.

Each test pins the exact path and query parameters the client sends for one
of the six calls, over an `httpx.MockTransport`, plus the error mappings
every caller relies on: 404 -> `JobNotFoundError`, a connect failure -> 503, a
timeout -> 504, any other >= 400 body -> 502 with the response text as its
detail's prefix.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from pypsa_app.backend.services.runs.compute import ComputeError, JobNotFoundError
from pypsa_app.backend.services.runs.compute.http import HttpComputeBackend
from snakedispatch.models import JobCreate

BASE_URL = "http://sd.local:9000"


def _status(
    job_id: str = "job-1",
    state: str = "queued",
    *,
    exit_code: int | None = None,
    git_sha: str | None = None,
    git_dirty: bool | None = None,
) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "state": state,
        "exit_code": exit_code,
        "git_sha": git_sha,
        "git_dirty": git_dirty,
    }


def _backend(handler: Any) -> HttpComputeBackend:
    client = httpx.Client(transport=httpx.MockTransport(handler), base_url=BASE_URL)
    return HttpComputeBackend(client)


# --- create (PUT) --------------------------------------------------------------


def test_create_puts_exact_path_and_body() -> None:
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["path"] = request.url.path
        captured["body"] = json.loads(request.content)
        return httpx.Response(201, json=_status("job-1", "queued"))

    backend = _backend(handler)

    result = backend.create("job-1", JobCreate(workdir_path="/work"))

    assert captured["method"] == "PUT"
    assert captured["path"] == "/jobs/job-1"
    assert captured["body"]["workdir_path"] == "/work"
    assert result.state == "queued"


# --- status (GET) ----------------------------------------------------------


def test_status_hits_exact_path_and_query() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/jobs/job-1"
        assert dict(request.url.params) == {"workdir": "/work"}
        return httpx.Response(200, json=_status("job-1", "running"))

    backend = _backend(handler)

    result = backend.status("job-1", "/work")

    assert result.state == "running"


def test_status_404_raises_job_not_found() -> None:
    backend = _backend(lambda request: httpx.Response(404))

    with pytest.raises(JobNotFoundError) as exc:
        backend.status("job-1", "/work")

    assert exc.value.status_code == 404


def test_connect_error_maps_to_503() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    backend = _backend(handler)

    with pytest.raises(ComputeError) as exc:
        backend.status("job-1", "/work")

    assert exc.value.status_code == 503


def test_timeout_maps_to_504() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("boom")

    backend = _backend(handler)

    with pytest.raises(ComputeError) as exc:
        backend.status("job-1", "/work")

    assert exc.value.status_code == 504


def test_500_body_maps_to_502_with_detail_prefix() -> None:
    backend = _backend(lambda request: httpx.Response(500, text="boom"))

    with pytest.raises(ComputeError) as exc:
        backend.status("job-1", "/work")

    assert exc.value.status_code == 502
    assert exc.value.detail.startswith("Compute backend error:")
    assert "boom" in exc.value.detail


# --- tail (GET) --------------------------------------------------------------


def test_tail_hits_exact_path_and_query() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/jobs/job-1/tail/console"
        assert dict(request.url.params) == {
            "workdir": "/work",
            "offset": "0",
            "limit": "65536",
        }
        return httpx.Response(
            200,
            json={
                "stream": "console",
                "offset": 0,
                "next_offset": 10,
                "data": "hi\n",
                "exited": False,
            },
        )

    backend = _backend(handler)

    result = backend.tail("job-1", "/work", "console", 0)

    assert result.data == "hi\n"
    assert result.next_offset == 10


# --- cancel (POST) -------------------------------------------------------------


def test_cancel_hits_exact_path_and_query() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/jobs/job-1/cancel"
        assert dict(request.url.params) == {"workdir": "/work"}
        return httpx.Response(200, json=_status("job-1", "exited", exit_code=1))

    backend = _backend(handler)

    result = backend.cancel("job-1", "/work")

    assert result.state == "exited"
    assert result.exit_code == 1


# --- delete (DELETE) -------------------------------------------------------------


def test_delete_hits_exact_path_and_query_and_returns_none() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "DELETE"
        assert request.url.path == "/jobs/job-1"
        assert dict(request.url.params) == {"workdir": "/work"}
        return httpx.Response(204)

    backend = _backend(handler)

    assert backend.delete("job-1", "/work") is None


# --- health (GET) ----------------------------------------------------------------


def test_health_parses_the_200_payload() -> None:
    backend = _backend(
        lambda request: httpx.Response(
            200,
            json={"status": "ok", "transport": True, "runtime": "unsafe-process"},
        )
    )

    health = backend.health()

    assert health is not None
    assert health.status == "ok"
    assert health.transport is True
    assert health.runtime == "unsafe-process"


def test_health_parses_the_503_degraded_payload() -> None:
    backend = _backend(
        lambda request: httpx.Response(
            503,
            json={"status": "degraded", "transport": False, "runtime": "disabled"},
        )
    )

    health = backend.health()

    assert health is not None
    assert health.status == "degraded"
    assert health.transport is False
    assert health.runtime == "disabled"


def test_health_returns_none_on_connect_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("boom")

    backend = _backend(handler)

    assert backend.health() is None


def test_health_returns_none_on_non_json_body() -> None:
    backend = _backend(lambda request: httpx.Response(200, text="not json"))

    assert backend.health() is None
