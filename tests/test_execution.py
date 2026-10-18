"""services/execution: the backend's client of runner's per-call shape.

Every call goes over HTTP to the execution host: the real agent app over ASGI
(`agent_asgi`) for the end-to-end tests, a mocked URL for the error mapping."""

import asyncio
import hashlib
import json
import sys
from pathlib import Path

import httpx
import pytest
import respx

import pypsa_app.backend.settings as settings_module
from agent_contract.schemas import CellRunJob
from pypsa_app.backend.services.execution import (
    ExecutionHostError,
    start_cell_run,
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
# Detached cell runs
# ---------------------------------------------------------------------------


def _cell_job(tmp_path: Path, codes: list[str] | None = None) -> CellRunJob:
    return CellRunJob(
        run_id="r1",
        report_id="rep1",
        push_url="http://api/api/v1/reports/rep1/runs/r1/push",
        token="tok",
        timeout=30,
        ordered_at=1.0,
        run=_cells_request(tmp_path, codes or ["1"]),
    )


async def test_start_cell_run_hands_the_job_to_the_agent_and_it_pushes(
    tmp_path: Path,
) -> None:
    from pypsa_app.backend.agent.main import create_app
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


async def test_cell_run_through_a_remote_runtime_runs_on_the_exec_host(
    tmp_path: Path,
) -> None:
    from pypsa_app.backend.agent.main import create_app
    from pypsa_app.backend.services.agent import endpoint
    from tests.helpers.agent_asgi import StreamingASGITransport, exec_host_runtime
    from tests.helpers.agent_push import FakeSink

    sink = FakeSink()
    project = tmp_path / "project"
    project.mkdir()
    async with exec_host_runtime(tmp_path) as runtime:
        app = create_app(runtime=runtime, sink_factory=lambda url, token: sink)
        async with app.router.lifespan_context(app):
            endpoint.configure("http://agent", lambda: StreamingASGITransport(app))
            try:
                await start_cell_run(_cell_job(project, ["print(6 * 7)"]))
                async with asyncio.timeout(30):
                    while sink.final is None:  # noqa: ASYNC110 polling a fake sink
                        await asyncio.sleep(0.01)
            finally:
                endpoint.reset()

    assert sink.final == "complete"
    cell = next(e for b in sink.batches for e in b.events if e.event == "cell")
    assert cell.data["ok"] is True
    assert cell.data["outputs"][0]["text"] == "42\n"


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


async def test_start_cell_run_without_an_endpoint_maps_to_503(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(settings_module.settings, "agent_service_url", None)
    with pytest.raises(ExecutionHostError) as err:
        await start_cell_run(_cell_job(tmp_path))
    assert err.value.status_code == 503
    assert err.value.detail == "Execution host is unreachable"
