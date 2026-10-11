"""services/execution: the backend's client of runner's per-call shape.

Every call goes over HTTP to the execution host: the real agent app over ASGI
(`agent_asgi`) for the end-to-end tests, a mocked URL for the error mapping."""

import hashlib
import json
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
import respx

import pypsa_app.backend.settings as settings_module
import runner.percall.executor as executor_module
from pypsa_app.backend.services.execution import (
    ExecutionHostError,
    stream_cell_run,
)
from runner.percall.cell_run import CellRunRequest, CellSpec
from runner.percall.models import ExecConfig, ExecProject
from runner.percall.runtime import ProcessRuntime

HOST = "http://agent:8000"


@pytest.fixture(autouse=True)
def _server_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module.settings, "mode", "server")
    monkeypatch.setattr(settings_module.settings, "agent_service_url", HOST)


def _exec_config() -> ExecConfig:
    return ExecConfig(
        python=sys.executable,
        timeout=30,
        output_cap=100_000,
        default_repo_url="https://example.com/wf.git",
        dryrun_timeout=30,
        report_run_timeout=30,
    )


def _project(tmp_path: Path) -> ExecProject:
    return ExecProject(project_id="p1", workdir=str(tmp_path))


def _hash(code: str) -> str:
    return hashlib.sha256(code.rstrip("\n").encode()).hexdigest()


def _cells_request(tmp_path: Path, codes: list[str]) -> CellRunRequest:
    return CellRunRequest(
        user_id="u1",
        cells=[CellSpec(index=i, hash=_hash(c), code=c) for i, c in enumerate(codes)],
        exec=_exec_config(),
        project=_project(tmp_path),
    )


# ---------------------------------------------------------------------------
# Error mapping
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("agent_asgi")
async def test_stream_cell_run_exec_disabled_maps_to_503(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(ProcessRuntime, "exec_allowed", False)
    with pytest.raises(ExecutionHostError) as err:
        _ = [e async for e in stream_cell_run(_cells_request(tmp_path, []))]
    assert err.value.status_code == 503
    assert err.value.detail == "Code execution is disabled on this instance"


@respx.mock
async def test_stream_cell_run_non_json_503_falls_back_to_the_body_text(
    tmp_path: Path,
) -> None:
    respx.post(f"{HOST}/cells/run").mock(
        return_value=httpx.Response(503, text="upstream gone")
    )
    with pytest.raises(ExecutionHostError) as err:
        _ = [e async for e in stream_cell_run(_cells_request(tmp_path, []))]
    assert err.value.status_code == 503
    assert err.value.detail == "upstream gone"


async def test_stream_cell_run_without_an_endpoint_maps_to_503(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(settings_module.settings, "agent_service_url", None)
    with pytest.raises(ExecutionHostError) as err:
        _ = [e async for e in stream_cell_run(_cells_request(tmp_path, []))]
    assert err.value.status_code == 503
    assert err.value.detail == "Execution host is unreachable"


# ---------------------------------------------------------------------------
# Cell runs
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("agent_asgi")
async def test_stream_cell_run_reaches_the_agent_cells_route(tmp_path: Path) -> None:
    events = [
        e
        async for e in stream_cell_run(
            _cells_request(tmp_path, ["print('hi')", "1 + 1"])
        )
    ]

    assert [e["event"] for e in events] == ["started", "cell", "started", "cell", "end"]
    assert events[1]["ok"] is True
    assert events[3]["ok"] is True
    assert events[-1] == {"event": "end", "outcome": "done", "detail": None}


@pytest.mark.usefixtures("agent_asgi")
async def test_stream_cell_run_executor_error_maps_to_503(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A busy or failed-to-start VM (`ExecutorError`) maps to the agent's 503
    and keeps its own detail."""

    async def _boom(
        *args: object, **kwargs: object
    ) -> AsyncIterator[dict[str, object]]:
        msg = "VM busy"
        raise executor_module.ExecutorError(msg)
        yield  # pragma: no cover - unreachable, keeps this an async generator

    import agent.main as agent_main

    monkeypatch.setattr(agent_main, "run_cells", _boom)

    with pytest.raises(ExecutionHostError) as err:
        _ = [e async for e in stream_cell_run(_cells_request(tmp_path, []))]
    assert err.value.status_code == 503
    assert err.value.detail == "VM busy"


@respx.mock
async def test_stream_cell_run_posts_the_request_and_parses_ndjson_lines(
    tmp_path: Path,
) -> None:
    body = (
        '{"event": "cell", "index": 0, "hash": "h", "ok": true, "outputs": []}\n'
        '{"event": "end", "outcome": "done", "detail": null}\n'
    )
    route = respx.post(f"{HOST}/cells/run").mock(
        return_value=httpx.Response(
            200, text=body, headers={"content-type": "application/x-ndjson"}
        )
    )
    request = _cells_request(tmp_path, ["1"])

    events = [e async for e in stream_cell_run(request)]

    assert [e["event"] for e in events] == ["cell", "end"]
    assert json.loads(route.calls[0].request.content) == request.model_dump(mode="json")


@respx.mock
async def test_stream_cell_run_unreachable_maps_to_503(tmp_path: Path) -> None:
    respx.post(f"{HOST}/cells/run").mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(ExecutionHostError) as err:
        _ = [e async for e in stream_cell_run(_cells_request(tmp_path, []))]
    assert err.value.status_code == 503


@respx.mock
async def test_stream_cell_run_upstream_error_maps_to_502(tmp_path: Path) -> None:
    respx.post(f"{HOST}/cells/run").mock(return_value=httpx.Response(500, text="boom"))
    with pytest.raises(ExecutionHostError) as err:
        _ = [e async for e in stream_cell_run(_cells_request(tmp_path, []))]
    assert err.value.status_code == 502
    assert err.value.detail == "Execution host error: boom"


@respx.mock
async def test_stream_cell_run_timeout_maps_to_504(tmp_path: Path) -> None:
    respx.post(f"{HOST}/cells/run").mock(side_effect=httpx.ReadTimeout("boom"))
    with pytest.raises(ExecutionHostError) as err:
        _ = [e async for e in stream_cell_run(_cells_request(tmp_path, []))]
    assert err.value.status_code == 504


@respx.mock
async def test_stream_cell_run_malformed_line_maps_to_502(tmp_path: Path) -> None:
    respx.post(f"{HOST}/cells/run").mock(
        return_value=httpx.Response(
            200, text="not json\n", headers={"content-type": "application/x-ndjson"}
        )
    )
    with pytest.raises(ExecutionHostError) as err:
        _ = [e async for e in stream_cell_run(_cells_request(tmp_path, []))]
    assert err.value.status_code == 502
    assert err.value.detail == "Execution host sent a malformed line"


@respx.mock
async def test_stream_cell_run_mid_stream_drop_closes_response(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A transport error partway through the NDJSON body maps to 502 and still
    closes the underlying response, rather than leaking the connection."""
    closed: list[bool] = []
    original_aclose = httpx.Response.aclose

    async def _tracking_aclose(self: httpx.Response) -> None:
        closed.append(True)
        await original_aclose(self)

    monkeypatch.setattr(httpx.Response, "aclose", _tracking_aclose)

    async def _broken_lines() -> AsyncIterator[str]:
        yield '{"event": "cell", "index": 0, "hash": "h", "ok": true, "outputs": []}'
        raise httpx.RemoteProtocolError("connection dropped mid-stream")

    respx.post(f"{HOST}/cells/run").mock(
        return_value=httpx.Response(
            200, headers={"content-type": "application/x-ndjson"}
        )
    )
    monkeypatch.setattr(httpx.Response, "aiter_lines", lambda self: _broken_lines())

    with pytest.raises(ExecutionHostError) as err:
        _ = [e async for e in stream_cell_run(_cells_request(tmp_path, []))]
    assert err.value.status_code == 502
    assert closed
