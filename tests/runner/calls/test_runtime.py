"""The runtime seam: build_runtime, ProcessRuntime and the exec host."""

from pathlib import Path

import pytest

from runner.calls.call import Call, collect
from runner.calls.executor import LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.calls.runtime import ProcessRuntime, build_runtime
from runner.envstore import DisabledEnvs, EnvStore
from runner.errors import RuntimeUnavailableError
from runner.pixi import PixiLayout
from tests.support.fakes.exec_host import (
    ExecutorRuntime,
    exec_host_over_asgi,
    exec_host_settings,
    host_shell,
)


async def test_build_runtime_returns_process_runtime_for_unsafe_process() -> None:
    runtime = build_runtime("unsafe-process")
    assert isinstance(runtime, ProcessRuntime)
    assert runtime.name == "unsafe-process"
    assert isinstance(runtime.surface().executor, LocalExecutor)


@pytest.mark.parametrize("name", ["disabled", "microvm"])
async def test_build_runtime_has_no_in_process_arm_for(name: str) -> None:
    with pytest.raises(RuntimeUnavailableError, match="no in-process runtime"):
        build_runtime(name)  # type: ignore[arg-type]


async def test_process_runtime_lifecycle_is_a_no_op() -> None:
    runtime = ProcessRuntime()
    await runtime.start()
    await runtime.stop()


def test_process_runtime_health_reports_unconfined() -> None:
    health = ProcessRuntime().health()
    assert health.runtime == "unsafe-process"
    assert health.kvm_available is None
    assert health.image_digest is None


def test_surface_is_built_once() -> None:
    runtime = ProcessRuntime()
    assert runtime.surface() is runtime.surface()


def test_the_two_executors_of_a_runtime_share_its_locks() -> None:
    runtime = ProcessRuntime(pixi=PixiLayout.from_root("/p"))
    surface = runtime.surface()
    assert isinstance(surface.executor, LocalExecutor)
    assert isinstance(surface.envs, EnvStore)
    installer = surface.envs._executor  # type: ignore[attr-defined]
    assert installer._locks is surface.executor._locks
    assert installer._locks is runtime._locks


def test_runtimes_do_not_share_locks() -> None:
    assert ProcessRuntime()._locks is not ProcessRuntime()._locks


async def test_a_tool_call_reaches_the_exec_host_and_returns_its_stdout(
    tmp_path: Path,
) -> None:
    workdir = tmp_path / "project"
    workdir.mkdir()
    async with exec_host_over_asgi(
        host_shell(),
        ExecutorRuntime(LocalExecutor("pixi", WorkdirLocks())),
        exec_host_settings(tmp_path),
    ) as client:
        result = await collect(
            client,
            Call(
                argv=["sh", "-c", "echo from-the-host"],
                cwd=workdir,
                timeout=20,
                output_cap=4096,
            ),
        )
    assert result.exit_code == 0
    assert "from-the-host" in result.stdout


def test_process_runtime_without_pixi_has_disabled_envs() -> None:
    assert isinstance(ProcessRuntime().surface().envs, DisabledEnvs)


def test_process_runtime_with_pixi_returns_an_env_store() -> None:
    runtime = ProcessRuntime(pixi=PixiLayout.from_root("/p"))
    assert isinstance(runtime.surface().envs, EnvStore)


def test_build_runtime_forwards_pixi_to_the_process_runtime() -> None:
    runtime = build_runtime("unsafe-process", pixi=PixiLayout.from_root("/p"))
    assert isinstance(runtime.surface().envs, EnvStore)


def test_build_runtime_forwards_the_install_timeout() -> None:
    runtime = build_runtime(
        "unsafe-process",
        pixi=PixiLayout.from_root("/p"),
        install_timeout=123,
    )
    assert runtime.surface().envs._install_timeout == 123  # type: ignore[attr-defined]
