"""services/execution: the backend's client of runner's per-call shape.

Every call goes over HTTP to the execution host: the real agent app over ASGI
(`agent_asgi`) for the end-to-end tests, a mocked URL for the error mapping."""

import asyncio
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
from agent_contract.schemas import CellRunJob
from pypsa_app.backend.services.execution import (
    ExecutionHostError,
    run_figure_script,
    start_cell_run,
    stream_cell_run,
)
from runner.percall.cell_run import CellRunRequest, CellSpec
from runner.percall.figure_run import FigureRunRequest, FigureRunResult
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


def _figure_request(tmp_path: Path, script: str = "pass") -> FigureRunRequest:
    return FigureRunRequest(
        user_id="u1",
        script=script,
        exec=_exec_config(),
        project=_project(tmp_path),
    )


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
# Figure scripts
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("agent_asgi")
async def test_run_figure_script_reaches_the_agent_figures_route(
    tmp_path: Path,
) -> None:
    script = (
        "import json\nimport sys\n"
        "with open(sys.argv[1], 'w') as f:\n"
        "    json.dump({'version': 1, 'option': {}, 'datasets': {}}, f)\n"
    )

    result = await run_figure_script(_figure_request(tmp_path, script))

    assert result.ok is True
    assert result.figure_json is not None
    assert json.loads(result.figure_json) == {
        "version": 1,
        "option": {},
        "datasets": {},
    }


@respx.mock
async def test_run_figure_script_posts_the_request_and_parses_the_result(
    tmp_path: Path,
) -> None:
    body = {
        "ok": True,
        "figure_json": "{}",
        "stdout": "",
        "stderr": "",
        "exit_code": 0,
        "timed_out": False,
        "error": None,
    }
    route = respx.post(f"{HOST}/figures/run").mock(
        return_value=httpx.Response(200, json=body)
    )
    request = _figure_request(tmp_path)

    result = await run_figure_script(request)

    assert result == FigureRunResult.model_validate(body)
    assert json.loads(route.calls[0].request.content) == request.model_dump(mode="json")


@respx.mock
async def test_run_figure_script_unreachable_maps_to_503(tmp_path: Path) -> None:
    respx.post(f"{HOST}/figures/run").mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(ExecutionHostError) as err:
        await run_figure_script(_figure_request(tmp_path))
    assert err.value.status_code == 503


@pytest.mark.usefixtures("agent_asgi")
async def test_run_figure_script_executor_error_maps_to_503(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A busy or failed-to-start VM on `/figures/run` keeps its own detail."""

    async def _boom(*args: object, **kwargs: object) -> FigureRunResult:
        msg = "VM busy"
        raise executor_module.ExecutorError(msg)

    import agent.main as agent_main

    monkeypatch.setattr(agent_main, "run_figure_script", _boom)
    with pytest.raises(ExecutionHostError) as err:
        await run_figure_script(_figure_request(tmp_path))
    assert err.value.status_code == 503
    assert err.value.detail == "VM busy"


@pytest.mark.usefixtures("agent_asgi")
async def test_run_figure_script_exec_disabled_maps_to_503(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(ProcessRuntime, "exec_allowed", False)
    with pytest.raises(ExecutionHostError) as err:
        await run_figure_script(_figure_request(tmp_path))
    assert err.value.status_code == 503
    assert err.value.detail == "Code execution is disabled on this instance"


@respx.mock
async def test_run_figure_script_non_json_503_falls_back_to_the_body_text(
    tmp_path: Path,
) -> None:
    respx.post(f"{HOST}/figures/run").mock(
        return_value=httpx.Response(503, text="upstream gone")
    )
    with pytest.raises(ExecutionHostError) as err:
        await run_figure_script(_figure_request(tmp_path))
    assert err.value.status_code == 503
    assert err.value.detail == "upstream gone"


async def test_run_figure_script_without_an_endpoint_maps_to_503(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(settings_module.settings, "agent_service_url", None)
    with pytest.raises(ExecutionHostError) as err:
        await run_figure_script(_figure_request(tmp_path))
    assert err.value.status_code == 503
    assert err.value.detail == "Execution host is unreachable"


@respx.mock
async def test_run_figure_script_upstream_error_maps_to_502(tmp_path: Path) -> None:
    respx.post(f"{HOST}/figures/run").mock(
        return_value=httpx.Response(500, text="boom")
    )
    with pytest.raises(ExecutionHostError) as err:
        await run_figure_script(_figure_request(tmp_path))
    assert err.value.status_code == 502
    assert err.value.detail == "Execution host error: boom"


@respx.mock
async def test_run_figure_script_timeout_maps_to_504(tmp_path: Path) -> None:
    respx.post(f"{HOST}/figures/run").mock(side_effect=httpx.ReadTimeout("boom"))
    with pytest.raises(ExecutionHostError) as err:
        await run_figure_script(_figure_request(tmp_path))
    assert err.value.status_code == 504


@respx.mock
async def test_run_figure_script_dropped_connection_maps_to_502(
    tmp_path: Path,
) -> None:
    respx.post(f"{HOST}/figures/run").mock(
        side_effect=httpx.RemoteProtocolError("dropped")
    )
    with pytest.raises(ExecutionHostError) as err:
        await run_figure_script(_figure_request(tmp_path))
    assert err.value.status_code == 502


@respx.mock
async def test_run_figure_script_malformed_result_maps_to_502(tmp_path: Path) -> None:
    respx.post(f"{HOST}/figures/run").mock(
        return_value=httpx.Response(200, json={"unexpected": 1})
    )
    with pytest.raises(ExecutionHostError) as err:
        await run_figure_script(_figure_request(tmp_path))
    assert err.value.status_code == 502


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


# ---------------------------------------------------------------------------
# Detached cell runs
# ---------------------------------------------------------------------------


def _cell_job(tmp_path: Path, codes: list[str] | None = None) -> CellRunJob:
    return CellRunJob(
        run_id="r1",
        report_id="rep1",
        push_url="http://api/api/v1/reports/rep1/runs/r1/push",
        token="tok",
        timeout=30,
        run=_cells_request(tmp_path, codes or ["1"]),
    )


async def test_start_cell_run_hands_the_job_to_the_agent_and_it_pushes(
    tmp_path: Path,
) -> None:
    from agent.main import create_app
    from pypsa_app.backend.services.agent import endpoint
    from tests.helpers.agent_asgi import StreamingASGITransport
    from tests.helpers.agent_push import FakeSink

    sink = FakeSink()
    urls: list[tuple[str, str]] = []

    def factory(url: str, token: str) -> FakeSink:
        urls.append((url, token))
        return sink

    app = create_app(runtime=ProcessRuntime(), sink_factory=factory)
    async with app.router.lifespan_context(app):
        endpoint.configure("http://agent", lambda: StreamingASGITransport(app))
        try:
            await start_cell_run(_cell_job(tmp_path))
            async with asyncio.timeout(30):
                while sink.final is None:  # noqa: ASYNC110 polling a fake sink
                    await asyncio.sleep(0.01)
        finally:
            endpoint.reset()

    assert urls == [("http://api/api/v1/reports/rep1/runs/r1/push", "tok")]
    assert sink.final == "complete"


@respx.mock
async def test_start_cell_run_posts_the_job_and_accepts_202(tmp_path: Path) -> None:
    route = respx.post(f"{HOST}/cell-runs").mock(
        return_value=httpx.Response(202, json={"accepted": True})
    )
    job = _cell_job(tmp_path)

    await start_cell_run(job)

    assert json.loads(route.calls[0].request.content) == job.model_dump(mode="json")


@respx.mock
async def test_start_cell_run_503_keeps_its_detail(tmp_path: Path) -> None:
    respx.post(f"{HOST}/cell-runs").mock(
        return_value=httpx.Response(503, json={"detail": "VM busy"})
    )
    with pytest.raises(ExecutionHostError) as err:
        await start_cell_run(_cell_job(tmp_path))
    assert (err.value.status_code, err.value.detail) == (503, "VM busy")


@respx.mock
async def test_start_cell_run_other_statuses_map_to_502(tmp_path: Path) -> None:
    respx.post(f"{HOST}/cell-runs").mock(return_value=httpx.Response(500, text="boom"))
    with pytest.raises(ExecutionHostError) as err:
        await start_cell_run(_cell_job(tmp_path))
    assert err.value.status_code == 502


@respx.mock
async def test_start_cell_run_unreachable_maps_to_503(tmp_path: Path) -> None:
    respx.post(f"{HOST}/cell-runs").mock(side_effect=httpx.ConnectError("boom"))
    with pytest.raises(ExecutionHostError) as err:
        await start_cell_run(_cell_job(tmp_path))
    assert err.value.status_code == 503


@respx.mock
async def test_start_cell_run_timeout_maps_to_504(tmp_path: Path) -> None:
    respx.post(f"{HOST}/cell-runs").mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(ExecutionHostError) as err:
        await start_cell_run(_cell_job(tmp_path))
    assert err.value.status_code == 504


@respx.mock
async def test_start_cell_run_dropped_connection_maps_to_502(tmp_path: Path) -> None:
    respx.post(f"{HOST}/cell-runs").mock(
        side_effect=httpx.RemoteProtocolError("dropped")
    )
    with pytest.raises(ExecutionHostError) as err:
        await start_cell_run(_cell_job(tmp_path))
    assert err.value.status_code == 502
