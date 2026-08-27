"""Local mode runs the vendored snakedispatch in-process.

A full run lifecycle goes through /api/v1/runs/ against the ASGI-mounted
snakedispatch app, with the ComputeBackend stubbed so no real snakemake runs.
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from contextlib import contextmanager
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

if TYPE_CHECKING:
    from collections.abc import Iterator

import pypsa_app.backend.services.snakedispatch_inprocess as sip
import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.auth.authenticate import _auth_disabled_user_id
from pypsa_app.backend.main import create_app
from pypsa_app.backend.services import backend_registry as registry_module
from pypsa_app.backend.services.snakedispatch import (
    SnakedispatchClient,
    SnakedispatchError,
)
from pypsa_app.backend.services.snakedispatch_inprocess import (
    LOCAL_BACKEND_URL,
    InProcessSnakedispatchClient,
)

API = "/api/v1"
JSON = {"Accept": "application/json"}


@pytest.fixture
def stub_backend(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Replace LocalBackend with a stub so execute_job runs no snakemake."""
    from snakedispatch.backends.base import KeyedPrepareResult  # noqa: PLC0415

    work_dir = str(tmp_path / "work")
    backend = AsyncMock()
    backend.accepts_local_path = True
    backend.accepts_workdir_key = True
    backend.prepare = AsyncMock(return_value=(work_dir, "main", "abc123"))
    backend.prepare_in_place = AsyncMock(return_value=(work_dir, "main", "abc123"))
    backend.prepare_keyed = AsyncMock(
        return_value=KeyedPrepareResult(
            work_dir=work_dir, git_ref="main", git_sha="abc123", git_dirty=False
        )
    )
    backend.setup = AsyncMock()
    backend.launch = AsyncMock()
    backend.restore_cache = AsyncMock(return_value=False)
    backend.save_cache = AsyncMock()
    backend.list_workflow_files = AsyncMock(
        return_value=[{"path": "results/output.csv", "size": 1234}]
    )
    backend.sync_snkmt_db = AsyncMock()
    backend.check_job_status = AsyncMock(return_value=None)
    backend.cleanup = AsyncMock()
    backend.cleanup_in_place = AsyncMock()

    async def _monitor(job_id, work_dir, log_callback, byte_offset=0):  # noqa: ANN001, ANN202, ARG001
        log_callback("hello from run")
        return 0

    backend.monitor = AsyncMock(side_effect=_monitor)

    monkeypatch.setattr(
        "snakedispatch.backends.local.LocalBackend",
        lambda config: backend,  # noqa: ARG005
    )
    return backend


@pytest.fixture
def local_app(tmp_path, monkeypatch: pytest.MonkeyPatch, stub_backend):
    """A local-mode app with in-process snakedispatch live for the test."""
    monkeypatch.setattr(settings_module.settings, "mode", "local")
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(
        settings_module.settings, "database_url", f"sqlite:///{tmp_path}/test.db"
    )
    # The auth-disabled user is process-cached. Drop a prior test's stale row.
    _auth_disabled_user_id.cache_clear()
    with TestClient(create_app()) as client:
        yield client


def _create_project(client: TestClient) -> str:
    res = client.post(f"{API}/projects/", headers=JSON, json={"name": "p"})
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _submit_run(client: TestClient, project_id: str | None = None) -> str:
    if project_id is None:
        project_id = _create_project(client)
    res = client.post(
        f"{API}/runs/",
        headers=JSON,
        json={
            "project_id": project_id,
            "workflow": "https://github.com/PyPSA/pypsa-eur",
        },
    )
    assert res.status_code == 201, res.text
    return res.json()["id"]


def _poll_status(client: TestClient, run_id: str, target: str) -> str:
    for _ in range(100):
        res = client.get(f"{API}/runs/{run_id}", headers=JSON)
        assert res.status_code == 200, res.text
        status = res.json()["status"]
        if status == target:
            return status
        time.sleep(0.05)
    return status


def test_local_lists_exactly_one_backend_named_local(local_app: TestClient) -> None:
    res = local_app.get(f"{API}/runs/backends", headers=JSON)

    assert res.status_code == 200, res.text
    backends = res.json()
    assert len(backends) == 1
    assert backends[0]["name"] == "local"


def test_run_reaches_completed(local_app: TestClient) -> None:
    run_id = _submit_run(local_app)

    assert _poll_status(local_app, run_id, "COMPLETED") == "COMPLETED"


def test_log_streaming_returns_bytes(local_app: TestClient) -> None:
    run_id = _submit_run(local_app)
    _poll_status(local_app, run_id, "COMPLETED")

    res = local_app.get(f"{API}/runs/{run_id}/logs", params={"format": "text"})

    assert res.status_code == 200
    assert isinstance(res.content, bytes)
    assert b"hello from run" in res.content


def test_registry_builds_inprocess_only_for_local_url() -> None:
    registry_module.backend_registry.clear()
    local_id = uuid.uuid4()
    remote_id = uuid.uuid4()

    registry_module.backend_registry.register(local_id, "local", LOCAL_BACKEND_URL)
    registry_module.backend_registry.register(remote_id, "remote", "http://sd:8000")

    local_client = registry_module.backend_registry.get_client(local_id)
    remote_client = registry_module.backend_registry.get_client(remote_id)

    assert isinstance(local_client, InProcessSnakedispatchClient)
    assert isinstance(remote_client, SnakedispatchClient)
    assert not isinstance(remote_client, InProcessSnakedispatchClient)


def test_client_for_backend_stays_http_for_server_url() -> None:
    row = registry_module.SnakedispatchBackend(name="remote", url="http://sd:8000")

    client = registry_module.client_for_backend(row)

    assert type(client) is SnakedispatchClient


# --- streaming bridge, over a controllable fake stream -------------------
#
# ASGITransport surfaces app exceptions at the transport boundary and buffers
# the body, so a fake client that yields chunks lazily is the only way to drive
# a genuine post-headers body error and a full-queue stall through the bridge.


class _FakeResponse:
    def __init__(self, status: int, chunks, fail_after: int | None) -> None:  # noqa: ANN001
        self.status_code = status
        self._chunks = chunks
        self._fail_after = fail_after

    async def aiter_bytes(self) -> object:
        sent = 0
        for chunk in self._chunks:
            yield chunk
            sent += 1
            if self._fail_after is not None and sent == self._fail_after:
                msg = "boom mid stream"
                raise RuntimeError(msg)


class _FakeStreamCM:
    def __init__(self, response: _FakeResponse) -> None:
        self._response = response

    async def __aenter__(self) -> _FakeResponse:
        return self._response

    async def __aexit__(self, *exc: object) -> bool:
        return False


class _FakeClient:
    def __init__(self, response: _FakeResponse) -> None:
        self._response = response

    def stream(self, *_a: object, **_kw: object) -> _FakeStreamCM:
        return _FakeStreamCM(self._response)

    async def aclose(self) -> None:
        pass


@contextmanager
def _bridge_over(response: _FakeResponse) -> Iterator[InProcessSnakedispatchClient]:
    """Wire the in-process client to a fake stream on its own loop thread."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    prev = sip._state
    sip._state = sip._LocalState(
        loop=loop,
        thread=thread,
        store=None,
        backend=None,
        client=_FakeClient(response),
        tasks=[],
    )
    try:
        yield InProcessSnakedispatchClient(LOCAL_BACKEND_URL)
    finally:
        if sip._state is None:
            # A test already ran stop_local_snakedispatch(), tearing the loop
            # down. Just restore the previous state.
            sip._state = prev
        else:
            # Let any in-flight pump unwind before killing the loop, so teardown
            # does not race a task that is mid-await.
            for stream in list(sip._state.streams):
                stream.abandoned.set()
            deadline = time.time() + 5
            while sip._state.streams and time.time() < deadline:
                time.sleep(0.02)
            sip._state = prev
            loop.call_soon_threadsafe(loop.stop)
            thread.join(timeout=5)
            loop.close()


def _endless_chunks() -> Iterator[bytes]:
    while True:
        yield b"x" * 16


def test_midstream_error_raises_not_truncates() -> None:
    response = _FakeResponse(200, [b"chunk-1", b"chunk-2"], fail_after=2)
    with _bridge_over(response) as client:
        received: list[bytes] = []
        with pytest.raises(SnakedispatchError):
            # extend keeps the chunks delivered before the failure raises.
            received.extend(client._proxy_stream("/logs"))

    assert b"".join(received) == b"chunk-1chunk-2"


def test_early_abandonment_unblocks_the_pump() -> None:
    response = _FakeResponse(200, _endless_chunks(), fail_after=None)
    with _bridge_over(response) as client:
        gen = client._proxy_stream("/logs")
        assert next(gen)  # pull one chunk, then walk away
        gen.close()

        # The pump must notice the abandoned consumer and finish, freeing its
        # queue-put worker rather than blocking forever on the full queue.
        deadline = time.time() + 5
        while sip._state.streams and time.time() < deadline:
            time.sleep(0.05)
        assert not sip._state.streams


def test_stop_unblocks_a_live_consumer() -> None:
    response = _FakeResponse(200, _endless_chunks(), fail_after=None)
    with _bridge_over(response) as client:
        gen = client._proxy_stream("/logs")
        assert next(gen)  # a consumer is now mid-drain

        drained = threading.Event()

        def _consume() -> None:
            try:
                for _ in gen:
                    pass
            except SnakedispatchError:
                pass
            finally:
                drained.set()

        threading.Thread(target=_consume, daemon=True).start()

        # Teardown while the consumer is still draining must unblock it, not
        # hang it waiting for a sentinel the cancelled pump never sends.
        sip.stop_local_snakedispatch()

        assert drained.wait(timeout=5), "consumer hung after teardown"
