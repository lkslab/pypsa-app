"""HTTP-boundary tests for the app's Snakedispatch launcher client.

Each test pins the exact path, query and body the client sends for the
launcher's stateless HTTP contract (PUT/GET/tail/cancel/delete/health), and
the three error mappings the app relies on everywhere it calls Snakedispatch,
404 -> a client-facing "not found", a connect failure -> 503, a timeout -> 504.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
import respx

from pypsa_app.backend.services.snakedispatch import (
    SnakedispatchClient,
    SnakedispatchError,
)

BASE_URL = "http://sd.local:9000"


@pytest.fixture
def client() -> SnakedispatchClient:
    return SnakedispatchClient(BASE_URL)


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


# --- health_check -------------------------------------------------------------


@respx.mock
def test_health_check_hits_exact_path(client: SnakedispatchClient) -> None:
    route = respx.get(f"{BASE_URL}/health").mock(
        return_value=httpx.Response(200, json={"status": "ok", "transport": True})
    )

    result = client.health_check()

    assert route.called
    assert result == {"status": "ok", "transport": True}


# --- create_job (PUT) ---------------------------------------------------------


@respx.mock
def test_create_job_puts_exact_path_and_body(client: SnakedispatchClient) -> None:
    payload = {"workdir_path": "/work", "configfile": "config/test.yaml"}
    route = respx.put(f"{BASE_URL}/jobs/job-1").mock(
        return_value=httpx.Response(201, json=_status("job-1", "queued"))
    )

    result = client.create_job("job-1", payload)

    assert route.called
    request = route.calls.last.request
    assert request.url.path == "/jobs/job-1"
    assert request.method == "PUT"
    assert json.loads(request.content) == payload
    assert result["state"] == "queued"


@respx.mock
def test_create_job_returns_200_body_for_an_existing_job(
    client: SnakedispatchClient,
) -> None:
    respx.put(f"{BASE_URL}/jobs/job-1").mock(
        return_value=httpx.Response(200, json=_status("job-1", "running"))
    )

    result = client.create_job("job-1", {"workdir_path": "/work"})

    assert result["state"] == "running"


# --- get_job -------------------------------------------------------------------


@respx.mock
def test_get_job_hits_exact_path_and_query(client: SnakedispatchClient) -> None:
    route = respx.get(f"{BASE_URL}/jobs/job-1").mock(
        return_value=httpx.Response(200, json=_status("job-1", "running"))
    )

    result = client.get_job("job-1", "/work")

    assert route.called
    request = route.calls.last.request
    assert request.url.path == "/jobs/job-1"
    assert dict(request.url.params) == {"workdir": "/work"}
    assert result["state"] == "running"


@respx.mock
def test_get_job_404_maps_to_not_found(client: SnakedispatchClient) -> None:
    respx.get(f"{BASE_URL}/jobs/job-1").mock(return_value=httpx.Response(404))

    with pytest.raises(SnakedispatchError) as exc_info:
        client.get_job("job-1", "/work")

    assert exc_info.value.status_code == 404
    assert exc_info.value.detail == "Job not found on Snakedispatch"


@respx.mock
def test_get_job_connect_error_maps_to_503(client: SnakedispatchClient) -> None:
    respx.get(f"{BASE_URL}/jobs/job-1").mock(side_effect=httpx.ConnectError("boom"))

    with pytest.raises(SnakedispatchError) as exc_info:
        client.get_job("job-1", "/work")

    assert exc_info.value.status_code == 503


@respx.mock
def test_get_job_timeout_maps_to_504(client: SnakedispatchClient) -> None:
    respx.get(f"{BASE_URL}/jobs/job-1").mock(side_effect=httpx.TimeoutException("boom"))

    with pytest.raises(SnakedispatchError) as exc_info:
        client.get_job("job-1", "/work")

    assert exc_info.value.status_code == 504


@respx.mock
def test_get_job_read_error_maps_to_503(client: SnakedispatchClient) -> None:
    """A mid-request connection reset (launcher redeploy) is a `TransportError`
    that isn't a `ConnectError`, so it must still be treated as transient
    rather than escaping to the flow's generic exception handler."""
    respx.get(f"{BASE_URL}/jobs/job-1").mock(side_effect=httpx.ReadError("boom"))

    with pytest.raises(SnakedispatchError) as exc_info:
        client.get_job("job-1", "/work")

    assert exc_info.value.status_code == 503


# --- tail ------------------------------------------------------------------


@respx.mock
def test_tail_hits_exact_path_and_query(client: SnakedispatchClient) -> None:
    route = respx.get(f"{BASE_URL}/jobs/job-1/tail/console").mock(
        return_value=httpx.Response(
            200,
            json={
                "stream": "console",
                "offset": 0,
                "next_offset": 10,
                "data": "hi\n",
                "exited": False,
            },
        )
    )

    result = client.tail("job-1", "/work", "console", 0)

    assert route.called
    request = route.calls.last.request
    assert request.url.path == "/jobs/job-1/tail/console"
    assert dict(request.url.params) == {"workdir": "/work", "offset": "0"}
    assert result["data"] == "hi\n"


@respx.mock
def test_tail_404_maps_to_not_found(client: SnakedispatchClient) -> None:
    respx.get(f"{BASE_URL}/jobs/job-1/tail/events").mock(
        return_value=httpx.Response(404)
    )

    with pytest.raises(SnakedispatchError) as exc_info:
        client.tail("job-1", "/work", "events", 0)

    assert exc_info.value.status_code == 404


# --- cancel_job ----------------------------------------------------------------


@respx.mock
def test_cancel_job_hits_exact_path_and_query(client: SnakedispatchClient) -> None:
    route = respx.post(f"{BASE_URL}/jobs/job-1/cancel").mock(
        return_value=httpx.Response(200, json=_status("job-1", "exited", exit_code=1))
    )

    result = client.cancel_job("job-1", "/work")

    assert route.called
    request = route.calls.last.request
    assert request.url.path == "/jobs/job-1/cancel"
    assert dict(request.url.params) == {"workdir": "/work"}
    assert result["state"] == "exited"


@respx.mock
def test_cancel_job_404_maps_to_not_found(client: SnakedispatchClient) -> None:
    respx.post(f"{BASE_URL}/jobs/job-1/cancel").mock(return_value=httpx.Response(404))

    with pytest.raises(SnakedispatchError) as exc_info:
        client.cancel_job("job-1", "/work")

    assert exc_info.value.status_code == 404


# --- delete_job ------------------------------------------------------------


@respx.mock
def test_delete_job_accepts_204_and_returns_none(client: SnakedispatchClient) -> None:
    route = respx.delete(f"{BASE_URL}/jobs/job-1").mock(
        return_value=httpx.Response(204)
    )

    result = client.delete_job("job-1", "/work")

    assert route.called
    request = route.calls.last.request
    assert request.url.path == "/jobs/job-1"
    assert dict(request.url.params) == {"workdir": "/work"}
    assert result is None


@respx.mock
def test_delete_job_404_maps_to_not_found(client: SnakedispatchClient) -> None:
    respx.delete(f"{BASE_URL}/jobs/job-1").mock(return_value=httpx.Response(404))

    with pytest.raises(SnakedispatchError) as exc_info:
        client.delete_job("job-1", "/work")

    assert exc_info.value.status_code == 404


# --- iter_console_lines --------------------------------------------------------


def test_iter_console_lines_yields_across_chunks_and_stops_on_empty_exited(
    client: SnakedispatchClient,
) -> None:
    responses = [
        {
            "stream": "console",
            "offset": 0,
            "next_offset": 5,
            "data": "a\nb\n",
            "exited": False,
        },
        {
            "stream": "console",
            "offset": 5,
            "next_offset": 8,
            "data": "c\n",
            "exited": False,
        },
        {
            "stream": "console",
            "offset": 8,
            "next_offset": 8,
            "data": "",
            "exited": True,
        },
    ]
    calls: list[int] = []

    def fake_tail(
        job_id: str, workdir: str, stream: str, offset: int
    ) -> dict[str, Any]:
        assert job_id == "job-1"
        assert workdir == "/work"
        assert stream == "console"
        calls.append(offset)
        return responses[len(calls) - 1]

    client.tail = fake_tail  # type: ignore[method-assign]

    lines = list(client.iter_console_lines("job-1", "/work"))

    assert lines == ["a", "b", "c"]
    assert calls == [0, 5, 8]


def test_iter_console_lines_sleeps_between_empty_non_exited_polls(
    client: SnakedispatchClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    responses = [
        {
            "stream": "console",
            "offset": 0,
            "next_offset": 0,
            "data": "",
            "exited": False,
        },
        {
            "stream": "console",
            "offset": 0,
            "next_offset": 0,
            "data": "",
            "exited": True,
        },
    ]
    calls: list[int] = []

    def fake_tail(
        job_id: str, workdir: str, stream: str, offset: int
    ) -> dict[str, Any]:
        calls.append(offset)
        return responses[len(calls) - 1]

    client.tail = fake_tail  # type: ignore[method-assign]

    sleeps: list[float] = []
    monkeypatch.setattr(
        "pypsa_app.backend.services.snakedispatch.time.sleep", sleeps.append
    )

    lines = list(client.iter_console_lines("job-1", "/work", poll_interval=0.25))

    assert lines == []
    assert sleeps == [0.25]
