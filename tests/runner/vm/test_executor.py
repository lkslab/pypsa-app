"""Unit tests for `MicroVMRuntime` and `MicroVMExecutor` over a started `VmHost` on the fake SDK."""

from __future__ import annotations

import asyncio
import shlex
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
from microsandbox import (
    ExecEventType,
    MicrosandboxError,
    Network,
)

from runner.calls.call import Call, ExecResult, collect
from runner.calls.policy import MountPolicy
from runner.control import APP_DIR
from runner.errors import VmStartError
from runner.vm import MicroVMRuntime, VmCap, VmHost, mounts
from runner.vm.executor import MicroVMExecutor
from runner.vm.host import KIND_CALL, LABEL_KIND
from runner.vm.spec import public_network
from tests.support.fakes.sdk import FakeExecEvent, FakeSandbox, FakeSandboxSDK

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


def _call(
    argv: list[str],
    cwd: Path,
    timeout: int = 5,
    output_cap: int = 1024,
    **fields: Any,
) -> Call:
    return Call(argv=argv, cwd=cwd, timeout=timeout, output_cap=output_cap, **fields)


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


async def test_surface_is_cached_and_installs_through_an_executor_over_the_same_host_and_locks(
    runtime: MicroVMRuntime,
    started_host: VmHost,
    fake_sdk: FakeSandboxSDK,
    created: list[FakeSandbox],
) -> None:
    surface = runtime.surface()
    envs = surface.envs

    assert runtime.surface() is surface
    assert isinstance(surface.executor, MicroVMExecutor)
    assert surface.executor._host is started_host
    assert envs._executor._host is started_host  # type: ignore[attr-defined]
    assert envs._executor._locks is surface.executor._locks  # type: ignore[attr-defined]

    layout = started_host.pixi
    env_dir = layout.envs_dir
    target = Path(env_dir) / "abc"
    target.mkdir(parents=True)
    result = await collect(
        envs._executor,
        _call(
            ["pixi", "install", "--locked"],
            target,
            timeout=5,
            output_cap=1024,
            job="install",
        ),
    )

    assert result.exit_code == 0
    [call] = fake_sdk.create_calls
    assert call["name"].startswith("install-")
    assert call["cpus"] == started_host.settings.install_cpus


async def test_tool_call_boots_the_shared_image_with_no_network(
    runtime: MicroVMRuntime,
    started_host: VmHost,
    fake_sdk: FakeSandboxSDK,
    workdir: Path,
) -> None:
    result = await collect(
        runtime.surface().executor,
        _call(["echo", "hi"], workdir, timeout=5, output_cap=1024),
    )

    assert result.exit_code == 0
    [call] = fake_sdk.create_calls
    assert call["image"] == f"oci:{started_host.image.ref}"
    assert call["network"] == Network.none()
    assert call["env"] == mounts.tool_env()
    assert call["labels"] == {LABEL_KIND: KIND_CALL}
    assert call["ephemeral"] is True
    assert call["max_duration"] == 35


async def test_readonly_paths_threads_paths_into_the_vm_volumes(
    runtime: MicroVMRuntime, fake_sdk: FakeSandboxSDK, workdir: Path
) -> None:
    record_path = workdir / "networks" / "a"

    result = await collect(
        runtime.surface().executor,
        _call(
            ["echo", "hi"],
            workdir,
            timeout=5,
            output_cap=1024,
            policy=MountPolicy(readonly_paths=[str(record_path)]),
        ),
    )

    assert result.exit_code == 0
    [call] = fake_sdk.create_calls
    mount = call["volumes"][str(record_path)]
    assert mount.bind == str(record_path)
    assert mount.readonly is True
    assert mount.host_permissions == mounts.HostPermissions.MIRROR


async def test_dryrun_call_boots_with_public_network_and_the_env_store(
    runtime: MicroVMRuntime,
    started_host: VmHost,
    fake_sdk: FakeSandboxSDK,
    workdir: Path,
) -> None:
    result = await collect(
        runtime.surface().executor,
        _call(
            ["pixi", "run", "snakemake", "-n"],
            workdir,
            timeout=5,
            output_cap=1024,
            job="dryrun",
        ),
    )

    assert result.exit_code == 0
    [call] = fake_sdk.create_calls
    assert call["network"] == public_network()
    assert call["env"] == mounts.guest_env()
    assert "PIXI_CACHE_DIR" not in call["env"]
    layout = started_host.pixi
    assert call["volumes"][layout.envs_dir].readonly is True
    assert layout.cache_dir not in call["volumes"]


async def test_install_call_boots_with_public_network_install_sizing_and_the_pixi_root(
    runtime: MicroVMRuntime, started_host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    layout = started_host.pixi
    env_dir = Path(layout.envs_dir) / "abc"
    env_dir.mkdir(parents=True)

    result = await collect(
        runtime.surface().executor,
        _call(
            ["pixi", "install", "--locked"],
            env_dir,
            timeout=5,
            output_cap=1024,
            job="install",
        ),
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


async def test_the_guest_exec_timeout_outlasts_the_call_deadline(
    runtime: MicroVMRuntime, created: list[FakeSandbox], workdir: Path
) -> None:
    """The host deadline must fire first, else the guest ends an overrun exec as FAILED."""
    await collect(
        runtime.surface().executor, _call(["true"], workdir, timeout=5, output_cap=1024)
    )
    _ = [
        item
        async for item in runtime.surface().executor.stream(
            _call(["true"], workdir, timeout=5, output_cap=1024)
        )
    ]

    timeouts = [c["timeout"] for vm in created for c in vm.exec_calls]
    assert len(timeouts) == 2
    assert all(t > 5 for t in timeouts)


async def test_workdir_readonly_records_a_read_only_workdir_volume(
    runtime: MicroVMRuntime, fake_sdk: FakeSandboxSDK, workdir: Path
) -> None:
    executor = runtime.surface().executor

    await collect(
        executor,
        _call(
            ["true"],
            workdir,
            timeout=5,
            output_cap=1024,
            policy=MountPolicy(workdir_readonly=True),
        ),
    )
    await collect(executor, _call(["true"], workdir, timeout=5, output_cap=1024))

    ro, rw = fake_sdk.create_calls
    assert ro["volumes"][str(workdir)].readonly is True
    assert rw["volumes"][str(workdir)].readonly is False


async def _run(executor: MicroVMExecutor, workdir: Path) -> None:
    await collect(executor, _call(["echo", "hi"], workdir, timeout=5, output_cap=1024))


async def _stream(executor: MicroVMExecutor, workdir: Path) -> None:
    _ = [
        item
        async for item in executor.stream(
            _call(["echo", "hi"], workdir, timeout=5, output_cap=1024)
        )
    ]


@pytest.mark.parametrize("call", [_run, _stream], ids=["collect", "stream"])
async def test_a_call_leaves_no_slot_and_no_shadow_root(
    call: Callable[..., Any],
    runtime: MicroVMRuntime,
    started_host: VmHost,
    created: list[FakeSandbox],
    workdir: Path,
) -> None:
    await call(runtime.surface().executor, workdir)

    [vm] = created
    assert vm.destroy_calls == 1
    _assert_clean(started_host)


@pytest.mark.parametrize("call", [_run, _stream], ids=["collect", "stream"])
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
    executor = runtime.surface().executor
    if call is _run:
        results.append(
            await collect(
                executor, _call(["echo", "hi"], workdir, timeout=5, output_cap=1024)
            )
        )
    else:
        results = [
            item
            async for item in executor.stream(
                _call(["echo", "hi"], workdir, timeout=5, output_cap=1024)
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


async def test_stream_destroys_the_vm_before_yielding_the_start_failure(
    runtime: MicroVMRuntime,
    started_host: VmHost,
    fake_sdk: FakeSandboxSDK,
    workdir: Path,
) -> None:
    fake_sdk.exec_error = MicrosandboxError("no exec")
    gen = runtime.surface().executor.stream(
        _call(["echo", "hi"], workdir, timeout=5, output_cap=1024)
    )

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
    gen = runtime.surface().executor.stream(
        _call(["echo"], workdir, timeout=5, output_cap=1024)
    )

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
        await collect(
            runtime.surface().executor,
            _call(["true"], workdir, timeout=5, output_cap=1024),
        )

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

    result = await collect(
        runtime.surface().executor,
        _call(["echo", "hi"], workdir, timeout=5, output_cap=1024),
    )

    assert result.exit_code == 0
    _assert_clean(started_host)


def test_each_runtime_has_its_own_lock_table(started_host: VmHost) -> None:
    first = MicroVMRuntime(started_host).surface().executor
    second = MicroVMRuntime(started_host).surface().executor

    assert first._locks is not second._locks  # type: ignore[attr-defined]


@pytest.fixture
def stdin_at_exec(
    fake_sdk: FakeSandboxSDK, workdir: Path
) -> list[tuple[str, list[str], str]]:
    """What each exec saw: its command, its args and the shadow's `.stdin` file."""
    seen: list[tuple[str, list[str], str]] = []
    real_create = fake_sdk.create

    async def _create(name: str, **kwargs: Any) -> FakeSandbox:
        sandbox = await real_create(name, **kwargs)
        shadow = Path(kwargs["volumes"][str(workdir / APP_DIR)].bind)
        real_exec = sandbox.exec_stream

        async def exec_stream(cmd: str, args: list[str], **kw: Any) -> Any:
            stdin = shadow / ".stdin"
            seen.append((cmd, args, stdin.read_text() if stdin.exists() else ""))
            return await real_exec(cmd, args, **kw)

        sandbox.exec_stream = exec_stream  # type: ignore[method-assign]
        return sandbox

    fake_sdk.create = _create  # type: ignore[method-assign]
    return seen


async def test_a_stdin_call_writes_the_script_to_the_shadow_and_nothing_to_the_workdir(
    runtime: MicroVMRuntime,
    started_host: VmHost,
    stdin_at_exec: list[tuple[str, list[str], str]],
    workdir: Path,
) -> None:
    result = await collect(
        runtime.surface().executor,
        _call(["python3", "-"], workdir, stdin="print(1)\n"),
    )

    assert result.exit_code == 0
    [(_cmd, _args, stdin)] = stdin_at_exec
    assert stdin == "print(1)\n"
    assert list(workdir.iterdir()) == []
    _assert_clean(started_host)


async def test_a_stdin_call_redirects_the_shadow_file_into_the_original_argv(
    runtime: MicroVMRuntime, created: list[FakeSandbox], workdir: Path
) -> None:
    await collect(
        runtime.surface().executor,
        _call(["python3", "-", "--flag"], workdir, stdin="x"),
    )

    [vm] = created
    [exec_call] = vm.exec_calls
    guest_path = shlex.quote(str(workdir / APP_DIR / ".stdin"))
    assert exec_call["cmd"] == "/bin/sh"
    assert exec_call["args"] == [
        "-c",
        f'exec "$0" "$@" < {guest_path}',
        "python3",
        "-",
        "--flag",
    ]
    assert exec_call["cwd"] == str(workdir)


async def test_a_call_without_stdin_execs_its_argv_directly(
    runtime: MicroVMRuntime, created: list[FakeSandbox], workdir: Path
) -> None:
    await collect(runtime.surface().executor, _call(["echo", "hi"], workdir))

    [vm] = created
    assert [(c["cmd"], c["args"]) for c in vm.exec_calls] == [("echo", ["hi"])]


@pytest.mark.parametrize(
    "fields",
    [{"job": "install", "stdin": "x"}, {"job": "run"}],
    ids=["stdin-under-install", "run-job"],
)
async def test_an_unsupported_call_raises_before_anything_boots(
    fields: dict[str, Any],
    runtime: MicroVMRuntime,
    started_host: VmHost,
    fake_sdk: FakeSandboxSDK,
    workdir: Path,
) -> None:
    with pytest.raises(ValueError, match=r"job class|stdin"):
        await collect(runtime.surface().executor, _call(["true"], workdir, **fields))

    assert fake_sdk.create_calls == []
    _assert_clean(started_host)


async def test_drop_past_cap_stops_lines_but_keeps_the_exit_code(
    runtime: MicroVMRuntime, fake_sdk: FakeSandboxSDK, workdir: Path
) -> None:
    fake_sdk.exec_events = [
        FakeExecEvent(ExecEventType.STDOUT, data=b"aaa\nbbb\nccc\n"),
        FakeExecEvent(ExecEventType.STDOUT, data=b"ddd\npartial"),
        FakeExecEvent(ExecEventType.EXITED, code=3),
    ]

    items = [
        item
        async for item in runtime.surface().executor.stream(
            _call(["sh"], workdir, output_cap=5, drop_past_cap=True)
        )
    ]

    assert items[:-1] == ["aaa", "bbb"]
    result = items[-1]
    assert isinstance(result, ExecResult)
    assert result.exit_code == 3
    assert not result.truncated


async def test_a_vm_call_result_carries_the_vm_seconds_and_class_cpus(
    runtime: MicroVMRuntime, started_host: VmHost, workdir: Path
) -> None:
    result = await collect(
        runtime.surface().executor, _call(["echo", "hi"], workdir, job="dryrun")
    )

    assert result.vm_seconds > 0
    assert result.vm_cpus == started_host.settings.dryrun_cpus


async def test_a_start_failure_result_still_carries_the_vm_metering(
    runtime: MicroVMRuntime, fake_sdk: FakeSandboxSDK, workdir: Path
) -> None:
    fake_sdk.exec_error = MicrosandboxError("no exec")

    result = await collect(runtime.surface().executor, _call(["echo", "hi"], workdir))

    assert result.exit_code == -1
    assert result.vm_seconds > 0
    assert result.vm_cpus > 0


@pytest.mark.parametrize("exec_fails", [False, True])
async def test_the_wait_for_a_vm_slot_is_not_billed_as_vm_seconds(
    runtime: MicroVMRuntime,
    started_host: VmHost,
    fake_sdk: FakeSandboxSDK,
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    exec_fails: bool,
) -> None:
    wait = 0.4
    reserve = started_host.cap.reserve
    loop = asyncio.get_running_loop()
    real_time = loop.time
    waited = 0.0

    async def slow_reserve(*args: Any, **kwargs: Any) -> None:
        # The slot wait moves the loop clock forward instead of sleeping.
        nonlocal waited
        waited = wait
        await reserve(*args, **kwargs)

    monkeypatch.setattr(loop, "time", lambda: real_time() + waited)

    monkeypatch.setattr(started_host.cap, "reserve", slow_reserve)
    if exec_fails:
        fake_sdk.exec_error = MicrosandboxError("no exec")

    result = await collect(runtime.surface().executor, _call(["echo", "hi"], workdir))

    assert 0 < result.vm_seconds < wait
