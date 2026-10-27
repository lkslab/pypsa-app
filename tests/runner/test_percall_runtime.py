"""The runtime seam: build_runtime, ProcessRuntime, DisabledRuntime and the exec host."""

from pathlib import Path

import pytest

from runner.envstore import DisabledEnvs, EnvStore
from runner.errors import ExecutorError, RuntimeUnavailableError
from runner.percall.executor import LocalExecutor
from runner.percall.runtime import (
    DisabledExecutor,
    DisabledRuntime,
    ProcessRuntime,
    build_runtime,
)
from runner.pixi import PixiLayout
from tests.helpers.streaming_asgi import exec_host_runtime


async def test_build_runtime_returns_process_runtime_for_unsafe_process() -> None:
    runtime = build_runtime("unsafe-process")
    assert isinstance(runtime, ProcessRuntime)
    assert runtime.name == "unsafe-process"
    assert runtime.exec_allowed is True


async def test_build_runtime_returns_disabled_runtime_by_default() -> None:
    runtime = build_runtime("disabled")
    assert isinstance(runtime, DisabledRuntime)
    assert runtime.name == "disabled"
    assert runtime.exec_allowed is False


async def test_build_runtime_refuses_microvm() -> None:
    with pytest.raises(RuntimeUnavailableError, match="no in-process runtime"):
        build_runtime("microvm")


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


async def test_a_tool_call_reaches_the_exec_host_and_returns_its_stdout(
    tmp_path: Path,
) -> None:
    workdir = tmp_path / "project"
    workdir.mkdir()
    async with exec_host_runtime(tmp_path) as runtime:
        result = await runtime.executor().run(
            ["sh", "-c", "echo from-the-host"], workdir, timeout=20, output_cap=4096
        )
    assert result.exit_code == 0
    assert "from-the-host" in result.stdout


def test_process_runtime_without_pixi_has_disabled_envs() -> None:
    assert isinstance(ProcessRuntime().envs(), DisabledEnvs)


def test_process_runtime_with_pixi_returns_an_env_store() -> None:
    runtime = ProcessRuntime(pixi=PixiLayout.from_root("/p"))
    assert isinstance(runtime.envs(), EnvStore)


def test_build_runtime_forwards_pixi_to_the_process_runtime() -> None:
    runtime = build_runtime("unsafe-process", pixi=PixiLayout.from_root("/p"))
    assert isinstance(runtime.envs(), EnvStore)


def test_build_runtime_forwards_the_install_timeout() -> None:
    runtime = build_runtime(
        "unsafe-process",
        pixi=PixiLayout.from_root("/p"),
        install_timeout=123,
    )
    assert runtime.envs()._install_timeout == 123


def test_disabled_runtime_has_disabled_envs() -> None:
    assert isinstance(DisabledRuntime().envs(), DisabledEnvs)
