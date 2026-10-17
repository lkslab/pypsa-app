"""The runtime seam: build_runtime, ProcessRuntime, DisabledRuntime, and the
agent service's lifespan/health/turns wiring on top of it."""

import asyncio
import json
import sys
import time
import types
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from pydantic import ValidationError
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel
from pydantic_ai.models.test import TestModel

import agent.jobs as jobs_module
import agent.main as agent_main
from agent.settings import AgentSettings
from agent.tools import agent as pydantic_agent
from runner.exechost.client import RemoteRuntime
from runner.percall.executor import ExecutorError, LocalExecutor
from runner.percall.runtime import (
    DisabledExecutor,
    DisabledRuntime,
    ProcessRuntime,
    RuntimeHealth,
    RuntimeUnavailableError,
    build_runtime,
)
from runner.settings import VmSettings
from tests.helpers.agent_asgi import exec_host_runtime
from tests.helpers.agent_push import FakeSink

# The failing-import tests never reach `VmCap` (it needs the microvm extra to
# import); build_runtime only forwards it.
_CAP: Any = object()


async def test_build_runtime_returns_process_runtime_for_unsafe_process() -> None:
    runtime = build_runtime("unsafe-process", VmSettings(), None)
    assert isinstance(runtime, ProcessRuntime)
    assert runtime.name == "unsafe-process"
    assert runtime.exec_allowed is True


async def test_build_runtime_returns_disabled_runtime_by_default() -> None:
    runtime = build_runtime("disabled", VmSettings(), None)
    assert isinstance(runtime, DisabledRuntime)
    assert runtime.name == "disabled"
    assert runtime.exec_allowed is False


async def test_build_runtime_microvm_raises_when_vm_import_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # runner.percall.vm may already be imported by another test module (e.g.
    # test_percall_vm.py at collection time), in which case the lazy import
    # would resolve from the `runner.percall` package's cached `vm` attribute
    # (checked before sys.modules) without re-touching `microsandbox`. Clear
    # both so build_runtime's lazy import re-executes runner/percall/vm.py and
    # hits the poisoned entry below.
    monkeypatch.delitem(sys.modules, "runner.percall.vm", raising=False)
    monkeypatch.delattr("runner.percall.vm", raising=False)
    monkeypatch.setitem(sys.modules, "microsandbox", None)
    vm = VmSettings(image="ghcr.io/x/runner:1", pixi_cache_dir="/cache/pixi")
    with pytest.raises(RuntimeUnavailableError):
        build_runtime("microvm", vm, _CAP)


async def test_build_runtime_microvm_propagates_a_broken_vm_import(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An installed microsandbox missing a symbol runner.percall.vm imports (an
    SDK bump renaming one, say) is a bug, not the missing extra: it must not
    come back as "install the microvm extra"."""
    monkeypatch.delitem(sys.modules, "runner.percall.vm", raising=False)
    monkeypatch.delattr("runner.percall.vm", raising=False)
    monkeypatch.setitem(sys.modules, "microsandbox", types.ModuleType("microsandbox"))
    vm = VmSettings(image="ghcr.io/x/runner:1", pixi_cache_dir="/cache/pixi")
    with pytest.raises(ImportError) as excinfo:
        build_runtime("microvm", vm, _CAP)
    assert not isinstance(excinfo.value, ModuleNotFoundError)


async def test_build_runtime_microvm_requires_a_cap() -> None:
    with pytest.raises(RuntimeUnavailableError, match="VmCap is required"):
        build_runtime("microvm", VmSettings(), None)


async def test_process_runtime_executor_is_local_executor() -> None:
    runtime = ProcessRuntime()
    await runtime.start()
    executor = runtime.executor()
    assert isinstance(executor, LocalExecutor)
    await runtime.stop()


def test_process_runtime_health_reports_unconfined() -> None:
    health = ProcessRuntime().health()
    assert health.runtime == "unsafe-process"
    assert health.kvm_available is None
    assert health.image_digest is None


def test_disabled_runtime_health() -> None:
    health = DisabledRuntime().health()
    assert health.runtime == "disabled"
    assert health.kvm_available is None


async def test_disabled_runtime_executor_refuses_to_run() -> None:
    runtime = DisabledRuntime()
    await runtime.start()
    executor = runtime.executor()
    assert isinstance(executor, DisabledExecutor)
    result = await executor.run(["echo", "hi"], cwd=None, timeout=5, output_cap=1024)
    assert result.stdout == ""
    assert result.stderr == "Code execution is disabled on this instance."
    assert result.exit_code == -1
    assert result.truncated is False
    assert result.timed_out is False
    await runtime.stop()


async def test_disabled_runtime_executor_stream_yields_only_the_disabled_result() -> (
    None
):
    executor = DisabledRuntime().executor()
    items = [
        item
        async for item in executor.stream(
            ["echo", "hi"], cwd=None, timeout=5, output_cap=1024
        )
    ]
    assert len(items) == 1
    result = items[0]
    assert result.stderr == "Code execution is disabled on this instance."
    assert result.exit_code == -1


async def test_disabled_runtime_executor_refuses_write_text(tmp_path: Path) -> None:
    executor = DisabledRuntime().executor()
    with pytest.raises(ExecutorError, match="disabled"):
        await executor.write_text("a.txt", "hi", tmp_path)
    assert not (tmp_path / "a.txt").exists()


def test_health_endpoint_reports_the_disabled_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_EXEC_RUNTIME", "disabled")
    with TestClient(agent_main.create_app()) as client:
        response = client.get("/health")
    assert response.json() == {
        "status": "ok",
        "runtime": "disabled",
        "image_digest": None,
        "kvm_available": None,
    }


def _turn_body(*, with_exec: bool = True) -> dict:
    body: dict = {
        "session_id": "s1",
        "message_id": "m1",
        "user_id": "u1",
        "prompt": "hi",
        "roles": {"chat": {"model": "claude", "base_url": "http://llm"}},
        "app": {"base_url": "http://app", "turn_token": "t"},
    }
    if with_exec:
        body["exec"] = {
            "python": "python3",
            "timeout": 30,
            "output_cap": 4096,
            "default_repo_url": "http://repo",
            "dryrun_timeout": 300,
            "report_run_timeout": 600,
        }
        body["project"] = {
            "project_id": "11111111-1111-1111-1111-111111111111",
            "workflow_url": "http://repo",
            "workdir": "/nonexistent",
        }
    return body


def _post_turn(client: TestClient, sink: FakeSink) -> None:
    """Start a turn (202, detached) and wait for its final push to the sink."""
    response = client.post("/turns", json=_turn_body(with_exec=True))
    assert response.status_code == 202
    assert response.json() == {"accepted": True}
    deadline = time.monotonic() + 10
    while sink.final is None:
        assert time.monotonic() < deadline, "turn never pushed its final batch"
        time.sleep(0.01)


def test_turns_hides_exec_tools_when_runtime_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_EXEC_RUNTIME", "disabled")
    model = TestModel(call_tools=[], custom_output_text="ok")
    sink = FakeSink()
    app = agent_main.create_app(sink_factory=lambda url, token: sink)
    with pydantic_agent.override(model=model), TestClient(app) as client:
        _post_turn(client, sink)

    names = {t.name for t in model.last_model_request_parameters.function_tools}
    assert "run_python" not in names
    assert "run_shell" not in names


def test_turns_wires_the_disabled_executor_when_runtime_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Hiding the tools is not the only guard: the loop's LocalExecutor
    default must never be what a disabled runtime's turn runs against."""
    monkeypatch.setenv("AGENT_EXEC_RUNTIME", "disabled")
    seen: dict[str, Any] = {}

    async def fake_turn_events(
        request: Any, *, executor: Any = None
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        seen["exec"] = request.exec
        seen["executor"] = executor
        yield ("done", {})

    monkeypatch.setattr(jobs_module, "turn_events", fake_turn_events)
    sink = FakeSink()
    app = agent_main.create_app(sink_factory=lambda url, token: sink)
    with TestClient(app) as client:
        _post_turn(client, sink)

    assert seen["exec"] is None
    assert isinstance(seen["executor"], DisabledExecutor)


def test_turns_exposes_exec_tools_when_runtime_allows_exec(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_EXEC_RUNTIME", "unsafe-process")
    model = TestModel(call_tools=[], custom_output_text="ok")
    sink = FakeSink()
    app = agent_main.create_app(sink_factory=lambda url, token: sink)
    with pydantic_agent.override(model=model), TestClient(app) as client:
        _post_turn(client, sink)

    names = {t.name for t in model.last_model_request_parameters.function_tools}
    assert "run_python" in names
    assert "run_shell" in names


class _FailingRuntime:
    name = "disabled"
    exec_allowed = False

    async def start(self) -> None:
        msg = "boom"
        raise RuntimeUnavailableError(msg)

    async def stop(self) -> None:
        return

    def health(self) -> RuntimeHealth:  # pragma: no cover, never reached
        raise AssertionError

    def executor(self):  # pragma: no cover, never reached
        raise AssertionError


def test_lifespan_start_failure_fails_test_client_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        agent_main, "build_runtime", lambda name, vm, cap: _FailingRuntime()
    )
    with pytest.raises(RuntimeUnavailableError), TestClient(agent_main.create_app()):
        pass


def test_exec_host_url_builds_a_remote_runtime_reported_by_health(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_EXEC_HOST_URL", "http://exec-host:1")
    monkeypatch.setenv("AGENT_EXEC_HOST_SECRET", "s" * 16)
    with TestClient(agent_main.create_app()) as client:
        runtime = client.app.state.runtime
        body = client.get("/health").json()
    assert isinstance(runtime, RemoteRuntime)
    assert body["status"] == "ok"
    assert body["runtime"] == "exec-host"


def test_exec_host_url_without_secret_fails_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_EXEC_HOST_URL", "http://exec-host:1")
    monkeypatch.delenv("AGENT_EXEC_HOST_SECRET", raising=False)
    with pytest.raises(ValidationError, match="must be set together"):
        AgentSettings()


def test_exec_host_secret_without_url_fails_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("AGENT_EXEC_HOST_URL", raising=False)
    monkeypatch.setenv("AGENT_EXEC_HOST_SECRET", "s" * 16)
    with pytest.raises(ValidationError, match="must be set together"):
        AgentSettings()


def test_microvm_is_not_an_agent_exec_runtime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_EXEC_RUNTIME", "microvm")
    with pytest.raises(ValidationError):
        AgentSettings()


async def test_a_turn_tool_call_reaches_the_exec_host_and_returns_its_stdout(
    tmp_path: Path,
) -> None:
    workdir = tmp_path / "project"
    workdir.mkdir()
    body = _turn_body()
    body["project"]["workdir"] = str(workdir)
    body["exec"]["python"] = sys.executable
    sink = FakeSink()

    async def stream_model(messages: list[Any], info: AgentInfo) -> Any:
        if len(messages) == 1:
            yield {
                0: DeltaToolCall(
                    name="run_shell",
                    json_args=json.dumps({"command": "echo from-the-host"}),
                )
            }
        else:
            yield "done"

    with respx.mock(assert_all_called=False) as router:
        router.get("http://app/api/v1/agent/workdir/live-run").mock(
            return_value=httpx.Response(
                200,
                json={
                    "run_id": None,
                    "status": None,
                    "name": None,
                    "cancellable": False,
                },
            )
        )
        async with exec_host_runtime(tmp_path) as runtime:
            app = agent_main.create_app(
                runtime=runtime, sink_factory=lambda url, token: sink
            )
            with pydantic_agent.override(
                model=FunctionModel(stream_function=stream_model)
            ):
                async with (
                    app.router.lifespan_context(app),
                    httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app), base_url="http://agent"
                    ) as http,
                ):
                    response = await http.post("/turns", json=body)
                    assert response.status_code == 202
                    async with asyncio.timeout(20):
                        while sink.final is None:  # noqa: ASYNC110 polling a fake sink
                            await asyncio.sleep(0.01)

    results = [
        e.data for b in sink.batches for e in b.events if e.event == "tool-result"
    ]
    assert results
    assert "from-the-host" in json.dumps(results)
