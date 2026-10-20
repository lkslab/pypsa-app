"""The runtime seam: build_runtime, ProcessRuntime, DisabledRuntime and the exec host."""

import sys
import types
from pathlib import Path
from typing import Any

import pytest

from runner.envstore import DisabledEnvs, EnvStore
from runner.percall.executor import ExecutorError, LocalExecutor
from runner.percall.runtime import (
    DisabledExecutor,
    DisabledRuntime,
    ProcessRuntime,
    RuntimeUnavailableError,
    build_runtime,
)
from runner.pixi import PixiLayout
from runner.settings import VmSettings
from tests.helpers.streaming_asgi import exec_host_runtime

# `VmCap` needs the microvm extra to import, and build_runtime only forwards it.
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
    vm = VmSettings(image="ghcr.io/x/runner:1", pixi_dir="/cache/pixi")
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
    vm = VmSettings(image="ghcr.io/x/runner:1", pixi_dir="/cache/pixi")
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
    runtime = build_runtime(
        "unsafe-process", None, None, pixi=PixiLayout.from_root("/p")
    )
    assert isinstance(runtime.envs(), EnvStore)


def test_build_runtime_forwards_the_install_timeout() -> None:
    runtime = build_runtime(
        "unsafe-process",
        None,
        None,
        pixi=PixiLayout.from_root("/p"),
        install_timeout=123,
    )
    assert runtime.envs()._install_timeout == 123


def test_disabled_runtime_has_disabled_envs() -> None:
    assert isinstance(DisabledRuntime().envs(), DisabledEnvs)
