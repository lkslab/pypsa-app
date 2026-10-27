"""Unit tests for `MicroVMRuntime` and `MicroVMExecutor` over a started `VmHost` on the fake SDK."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from microsandbox import (
    ExecEventType,
    MicrosandboxError,
    Network,
)

from runner.control import APP_DIR
from runner.errors import VmStartError, WriteRefusedError
from runner.percall.executor import ExecResult
from runner.percall.policy import MountPolicy
from runner.vm import MicroVMRuntime, VmCap, VmHost, mounts
from runner.vm.executor import MicroVMExecutor
from runner.vm.host import KIND_CALL, LABEL_KIND
from runner.vm.spec import public_network
from tests.runner.vm.fake_sdk import FakeExecEvent, FakeSandbox, FakeSandboxSDK

if TYPE_CHECKING:
    from collections.abc import Callable

    from runner.exechost.settings import VmSettings

OK_EVENTS = [
    FakeExecEvent(ExecEventType.STDOUT, data=b"ok\n"),
    FakeExecEvent(ExecEventType.EXITED, code=0),
]


@pytest.fixture
def created(fake_sdk: FakeSandboxSDK) -> list[FakeSandbox]:
    """Every `FakeSandbox` the fake's `create` built, kept past its destroy."""
    sandboxes: list[FakeSandbox] = []
    real_create = fake_sdk.create

    async def _create(name: str, **kwargs: Any) -> FakeSandbox:
        sandbox = await real_create(name, **kwargs)
        sandboxes.append(sandbox)
        return sandbox

    fake_sdk.create = _create  # type: ignore[method-assign]
    return sandboxes


@pytest.fixture
async def started_host(
    fake_sdk: FakeSandboxSDK, vm_settings: Callable[..., VmSettings]
) -> VmHost:
    fake_sdk.exec_events = list(OK_EVENTS)
    host = VmHost(vm_settings(), VmCap(4, 0.0))
    await host.start()
    # The boot probe's own create is `test_host.py`'s.
    fake_sdk.create_calls.clear()
    return host


@pytest.fixture
def runtime(started_host: VmHost) -> MicroVMRuntime:
    return MicroVMRuntime(started_host)


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    path = tmp_path / "work"
    path.mkdir()
    return path


def _shadow_roots() -> list[Path]:
    return list(Path(tempfile.gettempdir()).glob("pypsa-app-shadow-*"))


def _assert_clean(host: VmHost) -> None:
    assert host.cap._reserved == {}
    assert _shadow_roots() == []


async def test_health_carries_the_hosts_digest(
    runtime: MicroVMRuntime,
    started_host: VmHost,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("runner.vm.host.host_memory_mib", lambda: 16384)
    health = runtime.health()

    assert health.runtime == "microvm"
    assert health.image_digest == started_host.image_digest == "sha256:deadbeef"
    assert health.kvm_available is True


async def test_start_and_stop_are_no_ops(
    runtime: MicroVMRuntime, fake_sdk: FakeSandboxSDK
) -> None:
    await runtime.start()
    await runtime.stop()

    assert fake_sdk.create_calls == []


async def test_envs_is_cached_and_installs_through_an_executor_over_the_same_host(
    runtime: MicroVMRuntime,
    started_host: VmHost,
    fake_sdk: FakeSandboxSDK,
    created: list[FakeSandbox],
) -> None:
    envs = runtime.envs()

    assert runtime.envs() is envs
    assert isinstance(runtime.executor(), MicroVMExecutor)
    assert runtime.executor()._host is started_host

    layout = started_host.pixi
    env_dir = layout.envs_dir
    target = Path(env_dir) / "abc"
    target.mkdir(parents=True)
    result = await envs._executor.run(  # type: ignore[attr-defined]
        ["pixi", "install", "--locked"],
        target,
        timeout=5,
        output_cap=1024,
        job="install",
    )

    assert result.exit_code == 0
    [call] = fake_sdk.create_calls
    assert call["name"].startswith("install-")
    assert call["cpus"] == started_host.settings.install_cpus


async def test_tool_run_boots_the_shared_image_with_no_network(
    runtime: MicroVMRuntime,
    started_host: VmHost,
    fake_sdk: FakeSandboxSDK,
    workdir: Path,
) -> None:
    result = await runtime.executor().run(
        ["echo", "hi"], workdir, timeout=5, output_cap=1024
    )

    assert result.exit_code == 0
    [call] = fake_sdk.create_calls
    assert call["image"] == f"oci:{started_host.image.ref}"
    assert call["network"] == Network.none()
    assert call["env"] == mounts.tool_env()
    assert call["labels"] == {LABEL_KIND: KIND_CALL}
    assert call["ephemeral"] is True
    assert call["max_duration"] == 35


async def test_run_threads_readonly_paths_into_the_vm_volumes(
    runtime: MicroVMRuntime, fake_sdk: FakeSandboxSDK, workdir: Path
) -> None:
    record_path = workdir / "networks" / "a"

    result = await runtime.executor().run(
        ["echo", "hi"],
        workdir,
        timeout=5,
        output_cap=1024,
        policy=MountPolicy(readonly_paths=[str(record_path)]),
    )

    assert result.exit_code == 0
    [call] = fake_sdk.create_calls
    mount = call["volumes"][str(record_path)]
    assert mount.bind == str(record_path)
    assert mount.readonly is True
    assert mount.host_permissions == mounts.HostPermissions.MIRROR


async def test_dryrun_run_boots_with_public_network_and_the_env_store(
    runtime: MicroVMRuntime,
    started_host: VmHost,
    fake_sdk: FakeSandboxSDK,
    workdir: Path,
) -> None:
    result = await runtime.executor().run(
        ["pixi", "run", "snakemake", "-n"],
        workdir,
        timeout=5,
        output_cap=1024,
        job="dryrun",
    )

    assert result.exit_code == 0
    [call] = fake_sdk.create_calls
    assert call["network"] == public_network()
    assert call["env"] == mounts.guest_env()
    assert "PIXI_CACHE_DIR" not in call["env"]
    layout = started_host.pixi
    assert call["volumes"][layout.envs_dir].readonly is True
    assert layout.cache_dir not in call["volumes"]


async def test_install_run_boots_with_public_network_install_sizing_and_the_pixi_root(
    runtime: MicroVMRuntime, started_host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    layout = started_host.pixi
    env_dir = Path(layout.envs_dir) / "abc"
    env_dir.mkdir(parents=True)

    result = await runtime.executor().run(
        ["pixi", "install", "--locked"],
        env_dir,
        timeout=5,
        output_cap=1024,
        job="install",
    )

    assert result.exit_code == 0
    [call] = fake_sdk.create_calls
    settings = started_host.settings
    assert call["network"] == public_network()
    assert call["cpus"] == settings.install_cpus
    assert call["memory"] == settings.install_memory_mib
    assert call["env"] == mounts.guest_env()
    assert list(call["volumes"]) == [layout.root]
    assert call["volumes"][layout.root].readonly is not True


async def test_run_places_staged_files_in_the_guest_before_the_exec(
    runtime: MicroVMRuntime, created: list[FakeSandbox], workdir: Path
) -> None:
    """A `stage` entry is written through the guest fs ahead of the command, never on the host."""
    rel = ".pypsa-app/.stage-abc.py"

    result = await runtime.executor().run(
        ["python3", rel], workdir, timeout=5, output_cap=1024, stage={rel: "print(1)"}
    )

    assert result.exit_code == 0
    [vm] = created
    assert vm.log[-1] == ("write", str(workdir / rel), b"print(1)")
    assert [c["cmd"] for c in vm.exec_calls] == ["python3"]
    assert not (workdir / ".pypsa-app").exists()
    assert vm.destroy_calls == 1


async def test_stream_places_staged_files_in_the_guest_before_the_exec(
    runtime: MicroVMRuntime, created: list[FakeSandbox], workdir: Path
) -> None:
    rel = ".pypsa-app/.stage-abc.json"

    items = [
        item
        async for item in runtime.executor().stream(
            ["cat", rel], workdir, timeout=5, output_cap=1024, stage={rel: "{}"}
        )
    ]

    assert isinstance(items[-1], ExecResult)
    assert items[-1].exit_code == 0
    [vm] = created
    assert vm.log[-1] == ("write", str(workdir / rel), b"{}")
    assert [c["cmd"] for c in vm.exec_calls] == ["cat"]
    assert not (workdir / ".pypsa-app").exists()
    assert vm.destroy_calls == 1


async def test_the_guest_exec_timeout_outlasts_the_call_deadline(
    runtime: MicroVMRuntime, created: list[FakeSandbox], workdir: Path
) -> None:
    """The host deadline must fire first, else the guest ends an overrun exec as FAILED."""
    await runtime.executor().run(["true"], workdir, timeout=5, output_cap=1024)
    _ = [
        item
        async for item in runtime.executor().stream(
            ["true"], workdir, timeout=5, output_cap=1024
        )
    ]

    timeouts = [c["timeout"] for vm in created for c in vm.exec_calls]
    assert len(timeouts) == 2
    assert all(t > 5 for t in timeouts)


async def test_run_workdir_readonly_records_a_read_only_workdir_volume(
    runtime: MicroVMRuntime, fake_sdk: FakeSandboxSDK, workdir: Path
) -> None:
    executor = runtime.executor()

    await executor.run(
        ["true"],
        workdir,
        timeout=5,
        output_cap=1024,
        policy=MountPolicy(workdir_readonly=True),
    )
    await executor.run(["true"], workdir, timeout=5, output_cap=1024)

    ro, rw = fake_sdk.create_calls
    assert ro["volumes"][str(workdir)].readonly is True
    assert rw["volumes"][str(workdir)].readonly is False


async def test_write_text_threads_workdir_readonly_into_the_mount_table(
    runtime: MicroVMRuntime, fake_sdk: FakeSandboxSDK, workdir: Path
) -> None:
    await runtime.executor().write_text(
        "a.txt", "x", workdir, policy=MountPolicy(workdir_readonly=True)
    )

    [call] = fake_sdk.create_calls
    assert call["volumes"][str(workdir)].readonly is True


async def test_run_reports_a_staging_failure_as_a_result_not_a_raise(
    runtime: MicroVMRuntime,
    fake_sdk: FakeSandboxSDK,
    created: list[FakeSandbox],
    started_host: VmHost,
    workdir: Path,
) -> None:
    """Only placing the inputs failed, so the tool reports a result rather than a turn failure."""
    fake_sdk.fail_writes = True

    result = await runtime.executor().run(
        ["python3", "x.py"],
        workdir,
        timeout=5,
        output_cap=1024,
        stage={".pypsa-app/.stage-x.py": "print(1)"},
    )

    assert result.exit_code == -1
    assert "staged" in result.stderr
    [vm] = created
    assert vm.exec_calls == []
    assert vm.destroy_calls == 1
    _assert_clean(started_host)


async def test_write_text_writes_through_the_guest_fs_with_the_tool_mount_table(
    runtime: MicroVMRuntime,
    fake_sdk: FakeSandboxSDK,
    created: list[FakeSandbox],
    workdir: Path,
) -> None:
    await runtime.executor().write_text("results/notes/a.txt", "hello", workdir)

    [call] = fake_sdk.create_calls
    assert str(workdir) in call["volumes"]
    assert str(workdir / APP_DIR) in call["volumes"]
    assert call["network"] == Network.none()
    assert call["name"].startswith("write-")
    [vm] = created
    assert vm.log[-1] == ("write", str(workdir / "results/notes/a.txt"), b"hello")
    assert ("mkdir", str(workdir / "results")) in vm.log
    assert ("mkdir", str(workdir / "results/notes")) in vm.log
    # The fake records the write instead of landing it on the host.
    assert not (workdir / "results").exists()
    assert vm.destroy_calls == 1


async def test_write_text_refused_by_the_vm_raises_naming_the_path(
    runtime: MicroVMRuntime,
    fake_sdk: FakeSandboxSDK,
    created: list[FakeSandbox],
    started_host: VmHost,
    workdir: Path,
) -> None:
    fake_sdk.fail_writes = True

    with pytest.raises(WriteRefusedError, match=r"'\.git/config'"):
        await runtime.executor().write_text(".git/config", "[core]", workdir)

    [vm] = created
    assert vm.destroy_calls == 1
    _assert_clean(started_host)


async def _run(executor: MicroVMExecutor, workdir: Path) -> None:
    await executor.run(["echo", "hi"], workdir, timeout=5, output_cap=1024)


async def _stream(executor: MicroVMExecutor, workdir: Path) -> None:
    _ = [
        item
        async for item in executor.stream(
            ["echo", "hi"], workdir, timeout=5, output_cap=1024
        )
    ]


async def _write(executor: MicroVMExecutor, workdir: Path) -> None:
    await executor.write_text("a.txt", "x", workdir)


@pytest.mark.parametrize(
    "call", [_run, _stream, _write], ids=["run", "stream", "write"]
)
async def test_a_call_leaves_no_slot_and_no_shadow_root(
    call: Callable[..., Any],
    runtime: MicroVMRuntime,
    started_host: VmHost,
    created: list[FakeSandbox],
    workdir: Path,
) -> None:
    await call(runtime.executor(), workdir)

    [vm] = created
    assert vm.destroy_calls == 1
    _assert_clean(started_host)


@pytest.mark.parametrize("call", [_run, _stream], ids=["run", "stream"])
async def test_a_failed_exec_start_still_destroys_the_vm(
    call: Callable[..., Any],
    runtime: MicroVMRuntime,
    started_host: VmHost,
    fake_sdk: FakeSandboxSDK,
    created: list[FakeSandbox],
    workdir: Path,
) -> None:
    fake_sdk.exec_error = MicrosandboxError("no exec")

    results: list[ExecResult] = []
    executor = runtime.executor()
    if call is _run:
        results.append(
            await executor.run(["echo", "hi"], workdir, timeout=5, output_cap=1024)
        )
    else:
        results = [
            item
            async for item in executor.stream(
                ["echo", "hi"], workdir, timeout=5, output_cap=1024
            )
            if isinstance(item, ExecResult)
        ]

    [result] = results
    assert result.exit_code == -1
    assert "could not be started" in result.stderr
    assert "MicrosandboxError" in result.stderr
    [vm] = created
    assert vm.destroy_calls == 1
    _assert_clean(started_host)


async def test_stream_reports_a_staging_failure_as_a_result_and_destroys_the_vm(
    runtime: MicroVMRuntime,
    started_host: VmHost,
    fake_sdk: FakeSandboxSDK,
    created: list[FakeSandbox],
    workdir: Path,
) -> None:
    fake_sdk.fail_writes = True

    items = [
        item
        async for item in runtime.executor().stream(
            ["python3", "x.py"],
            workdir,
            timeout=5,
            output_cap=1024,
            stage={".pypsa-app/.stage-x.py": "print(1)"},
        )
    ]

    [result] = items
    assert isinstance(result, ExecResult)
    assert result.exit_code == -1
    assert "staged" in result.stderr
    [vm] = created
    assert vm.exec_calls == []
    assert vm.destroy_calls == 1
    _assert_clean(started_host)


async def test_stream_destroys_the_vm_before_yielding_the_start_failure(
    runtime: MicroVMRuntime,
    started_host: VmHost,
    fake_sdk: FakeSandboxSDK,
    workdir: Path,
) -> None:
    fake_sdk.exec_error = MicrosandboxError("no exec")
    gen = runtime.executor().stream(["echo", "hi"], workdir, timeout=5, output_cap=1024)

    result = await gen.__anext__()

    assert isinstance(result, ExecResult)
    assert "could not be started" in result.stderr
    # Checked while the consumer holds the result, before the generator resumes.
    assert fake_sdk.handles == {}
    _assert_clean(started_host)
    await gen.aclose()


async def test_a_stream_closed_early_destroys_the_vm(
    runtime: MicroVMRuntime,
    started_host: VmHost,
    fake_sdk: FakeSandboxSDK,
    created: list[FakeSandbox],
    workdir: Path,
) -> None:
    fake_sdk.exec_events = [
        FakeExecEvent(ExecEventType.STDOUT, data=b"one\ntwo\n"),
        FakeExecEvent(ExecEventType.EXITED, code=0),
    ]
    gen = runtime.executor().stream(["echo"], workdir, timeout=5, output_cap=1024)

    assert await gen.__anext__() == "one"
    await gen.aclose()

    [vm] = created
    assert vm.destroy_calls == 1
    _assert_clean(started_host)


async def test_a_boot_failure_raises_vm_start_error_and_leaves_nothing(
    runtime: MicroVMRuntime,
    started_host: VmHost,
    fake_sdk: FakeSandboxSDK,
    workdir: Path,
) -> None:
    fake_sdk.create_error = MicrosandboxError

    with pytest.raises(VmStartError, match="The VM failed to start"):
        await runtime.executor().run(["true"], workdir, timeout=5, output_cap=1024)

    _assert_clean(started_host)


async def test_a_destroy_failure_is_swallowed_and_still_frees_the_slot(
    runtime: MicroVMRuntime,
    started_host: VmHost,
    fake_sdk: FakeSandboxSDK,
    workdir: Path,
) -> None:
    real_create = fake_sdk.create

    async def _create(name: str, **kwargs: Any) -> FakeSandbox:
        sandbox = await real_create(name, **kwargs)
        sandbox.destroy_error = MicrosandboxError("stuck")
        return sandbox

    fake_sdk.create = _create  # type: ignore[method-assign]

    result = await runtime.executor().run(
        ["echo", "hi"], workdir, timeout=5, output_cap=1024
    )

    assert result.exit_code == 0
    _assert_clean(started_host)
