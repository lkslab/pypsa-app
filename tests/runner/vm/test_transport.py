"""Unit tests for `MicroVMTransport` over a started `VmHost` on the fake SDK."""

from __future__ import annotations

import asyncio
import logging
import os
import shlex
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

import pytest
from microsandbox import (
    MicrosandboxError,
    SandboxNotFoundError,
    SandboxStatus,
    StopTimeoutError,
)

from runner import control
from runner.config import RunnerConfig
from runner.errors import LaunchError, RunnerBusyError
from runner.models import UsageSample
from runner.transports import LocalFiles, ProcessTransport
from runner.vm import MicroVMTransport, VmCap, VmHost
from runner.vm import host as host_module
from runner.vm import transport as transport_module
from runner.vm.host import LABEL_JOB, LABEL_KIND, LABEL_WORKDIR
from runner.vm.transport import vm_name
from tests.support.fakes.sdk import FakeImage, FakeSandbox, FakeSandboxSDK
from tests.support.waiting import async_wait_for

if TYPE_CHECKING:
    from collections.abc import Callable

    from runner.exechost.settings import VmSettings

WORKDIR = "/work/project"
JOB_ID = "job-1"


@pytest.fixture(autouse=True)
def _real_workdir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A spawn writes the run's `vm.json`, so the workdir must exist on disk."""
    monkeypatch.setattr(sys.modules[__name__], "WORKDIR", str(tmp_path / "project"))


class MakeTransport(Protocol):
    async def __call__(self, *, max_vms: int = 1, **config: Any) -> MicroVMTransport:
        """A transport over a started host whose cap is sized `max_vms` and answers busy at once, `config` overriding `RunnerConfig` fields."""
        ...


def _seed(
    sdk: FakeSandboxSDK,
    *,
    name: str,
    status: SandboxStatus = SandboxStatus.RUNNING,
    labels: dict[str, str] | None = None,
    workdir: str | None = None,
) -> FakeSandbox:
    """A VM the SDK already holds, as a previous exec host left it."""
    sandbox = FakeSandbox(sdk, name=name, status=status, labels=labels, workdir=workdir)
    sdk.handles[name] = sandbox
    return sandbox


async def _start_host(
    vm_settings: Callable[..., VmSettings], fake_sdk: FakeSandboxSDK, max_vms: int
) -> VmHost:
    host = VmHost(vm_settings(), VmCap(max_vms, 0.0))
    await host.start()
    # The boot probe's own create is `test_host.py`'s, not the transport's.
    fake_sdk.create_calls.clear()
    return host


@pytest.fixture
async def started_host(
    fake_sdk: FakeSandboxSDK, vm_settings: Callable[..., VmSettings]
) -> VmHost:
    return await _start_host(vm_settings, fake_sdk, 1)


@pytest.fixture
def make_transport(
    fake_sdk: FakeSandboxSDK, vm_settings: Callable[..., VmSettings]
) -> MakeTransport:
    async def _make(*, max_vms: int = 1, **config: Any) -> MicroVMTransport:
        host = await _start_host(vm_settings, fake_sdk, max_vms)
        config.setdefault("local_runtime", "microvm")
        config.setdefault("pixi", host.pixi)
        return MicroVMTransport(RunnerConfig(**config), host)

    return _make


class TestSpawnDetached:
    async def test_boots_idle_then_daemonises_the_wrapper(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        transport = await make_transport()
        script = str(tmp_path / "run.sh")

        await transport.spawn_detached(
            script, job_id=JOB_ID, workdir=WORKDIR, max_duration=3600
        )

        [call] = fake_sdk.create_calls
        assert call["name"] == f"run-{JOB_ID}"
        # The VM boots idle, the wrapper is not its main command.
        assert "cmd" not in call
        assert call["labels"] == {
            LABEL_KIND: "run",
            LABEL_JOB: JOB_ID,
            LABEL_WORKDIR: WORKDIR,
        }
        assert call["max_duration"] == 3600
        assert call["detached"] is True
        assert call["ephemeral"] is False

        # The wrapper is daemonised by a follow-up shell call, then detached.
        handle = fake_sdk.handles[f"run-{JOB_ID}"]
        [shell_call] = handle.shell_calls
        assert shell_call["command"] == (
            f"setsid bash {shlex.quote(script)} </dev/null >/dev/null 2>&1 &"
        )
        assert shell_call["cwd"] == WORKDIR
        assert handle.detached is True

    async def test_wrapper_launch_failure_tears_down_the_sandbox(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """A booted VM whose wrapper launch fails is destroyed before the `LaunchError` propagates, so it holds no slot."""

        fake_sdk.shell_error = MicrosandboxError("shell failed")
        transport = await make_transport()
        name = vm_name(JOB_ID)

        with (
            caplog.at_level(logging.WARNING),
            pytest.raises(LaunchError, match="The run VM failed to start"),
        ):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        # The sandbox was created, then destroyed on the failed launch.
        assert len(fake_sdk.create_calls) == 1
        assert name not in fake_sdk.handles
        assert any(
            r.levelno == logging.WARNING and r.job_id == JOB_ID for r in caplog.records
        )

    async def test_raises_runner_busy_at_the_cap(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        transport = await make_transport(max_vms=1)
        _seed(
            fake_sdk,
            name="run-other",
            status=SandboxStatus.RUNNING,
            labels={LABEL_KIND: "run"},
        )

        with pytest.raises(RunnerBusyError):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )
        assert fake_sdk.create_calls == []

    async def test_running_duplicate_is_treated_as_success(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        """At `max_vms=1`, an idempotent relaunch of a live job does not count its own sandbox against the cap."""
        transport = await make_transport(max_vms=1)
        name = vm_name(JOB_ID)
        _seed(
            fake_sdk,
            name=name,
            status=SandboxStatus.RUNNING,
            labels={LABEL_KIND: "run"},
        )

        await transport.spawn_detached(
            str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
        )

        # No second create for a duplicate that is already live.
        assert len(fake_sdk.create_calls) == 1

    async def test_stopped_duplicate_is_destroyed_and_recreated(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        transport = await make_transport(max_vms=1)
        name = vm_name(JOB_ID)
        stale = _seed(
            fake_sdk,
            name=name,
            status=SandboxStatus.STOPPED,
            labels={LABEL_KIND: "run"},
        )

        await transport.spawn_detached(
            str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
        )

        assert stale.destroy_calls == 1
        assert len(fake_sdk.create_calls) == 2
        assert fake_sdk.handles[name].vm_status == SandboxStatus.RUNNING

    async def test_generic_microsandbox_error_becomes_launch_error_with_warning(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        transport = await make_transport()
        fake_sdk.create_error = MicrosandboxError

        with (
            caplog.at_level(logging.WARNING),
            pytest.raises(LaunchError, match="The run VM failed to start"),
        ):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        [record] = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert record.job_id == JOB_ID
        assert record.exc_info is not None

    async def test_generic_microsandbox_error_on_recreate_becomes_launch_error(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """The same mapping applies to the recreate in `_replace_stale_vm`."""
        name = vm_name(JOB_ID)
        _seed(fake_sdk, name=name, status=SandboxStatus.STOPPED)
        transport = await make_transport()
        fake_sdk.create_error = MicrosandboxError

        with (
            caplog.at_level(logging.WARNING),
            pytest.raises(LaunchError, match="The run VM failed to start"),
        ):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        [record] = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert record.job_id == JOB_ID
        assert record.exc_info is not None


class TestIsAlive:
    async def test_true_for_starting_or_running(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        transport = await make_transport()
        name = vm_name(JOB_ID)
        for status in (SandboxStatus.STARTING, SandboxStatus.RUNNING):
            _seed(fake_sdk, name=name, status=status)
            assert await transport.is_alive(JOB_ID, WORKDIR) is True

    async def test_false_for_other_statuses(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        transport = await make_transport()
        name = vm_name(JOB_ID)
        for status in (SandboxStatus.STOPPED, SandboxStatus.CRASHED):
            _seed(fake_sdk, name=name, status=status)
            assert await transport.is_alive(JOB_ID, WORKDIR) is False

    async def test_false_when_sandbox_not_found(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        transport = await make_transport()
        assert await transport.is_alive(JOB_ID, WORKDIR) is False

    async def test_no_handle_is_alive_inside_the_launch_window(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        transport = await make_transport()
        workdir = str(tmp_path)
        script = Path(control.control_file(workdir, JOB_ID, control.RUN_SCRIPT))
        script.parent.mkdir(parents=True)
        script.write_text("#!/bin/bash\n")

        assert await transport.is_alive(JOB_ID, workdir) is True

    async def test_no_handle_is_dead_outside_the_launch_window(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        transport = await make_transport()
        workdir = str(tmp_path)
        script = Path(control.control_file(workdir, JOB_ID, control.RUN_SCRIPT))
        script.parent.mkdir(parents=True)
        script.write_text("#!/bin/bash\n")
        past = time.time() - 3600
        os.utime(script, (past, past))

        assert await transport.is_alive(JOB_ID, workdir) is False

    async def test_launch_timeout_comes_from_the_config(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        transport = await make_transport(launch_timeout=1000.0)
        workdir = str(tmp_path)
        script = Path(control.control_file(workdir, JOB_ID, control.RUN_SCRIPT))
        script.parent.mkdir(parents=True)
        script.write_text("#!/bin/bash\n")
        past = time.time() - 500
        os.utime(script, (past, past))

        assert await transport.is_alive(JOB_ID, workdir) is True


class TestProbe:
    async def test_none_when_kvm_is_available(
        self, make_transport: MakeTransport, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(transport_module, "kvm_available", lambda: True)

        assert await (await make_transport()).probe() is None

    async def test_names_the_missing_kvm_otherwise(
        self, make_transport: MakeTransport, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(transport_module, "kvm_available", lambda: False)

        assert (
            await (await make_transport()).probe()
            == "KVM is not available on this host"
        )


class TestTerminate:
    async def test_force_maps_to_kill(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        transport = await make_transport()
        name = vm_name(JOB_ID)
        handle = _seed(fake_sdk, name=name, status=SandboxStatus.RUNNING)

        result = await transport.terminate(JOB_ID, WORKDIR, force=True)

        assert result is True
        assert handle.kill_calls == 1
        assert handle.stop_calls == 0

    async def test_default_maps_to_stop(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        transport = await make_transport()
        name = vm_name(JOB_ID)
        handle = _seed(fake_sdk, name=name, status=SandboxStatus.RUNNING)

        result = await transport.terminate(JOB_ID, WORKDIR)

        assert result is True
        assert handle.stop_calls == 1
        assert handle.kill_calls == 0

    async def test_default_escalates_to_kill_when_stop_times_out(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        transport = await make_transport()
        name = vm_name(JOB_ID)
        handle = _seed(fake_sdk, name=name, status=SandboxStatus.RUNNING)

        handle.stop_error = StopTimeoutError(name)

        assert await transport.terminate(JOB_ID, WORKDIR) is True
        assert handle.stop_calls == 1
        assert handle.kill_calls == 1

    async def test_false_when_not_found(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        transport = await make_transport()
        assert await transport.terminate(JOB_ID, WORKDIR) is False

    async def test_missing_sandbox_records_the_job_id(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        transport = await make_transport()

        await transport.terminate(JOB_ID, WORKDIR)

        assert JOB_ID in transport._cancelled_during_launch

    async def test_booting_sandbox_stop_cannot_reach_records_the_job_id(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        """A VM still booting is listed before `stop` can reach it, and that cancel leaves the tombstone instead of raising."""
        transport = await make_transport()
        name = vm_name(JOB_ID)
        handle = _seed(fake_sdk, name=name, status=SandboxStatus.STARTING)

        handle.stop_error = SandboxNotFoundError(name)

        assert await transport.terminate(JOB_ID, WORKDIR) is False
        assert JOB_ID in transport._cancelled_during_launch

    async def test_live_sandbox_is_not_recorded(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        transport = await make_transport()
        name = vm_name(JOB_ID)
        _seed(fake_sdk, name=name, status=SandboxStatus.RUNNING)

        await transport.terminate(JOB_ID, WORKDIR)

        assert JOB_ID not in transport._cancelled_during_launch


class TestCancelDuringLaunch:
    """A cancel landing while the run VM is being created still wins, `spawn_detached` destroying the sandbox it just booted."""

    async def test_terminate_landing_during_boot_destroys_the_fresh_sandbox_and_raises(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """`terminate` running concurrently with `spawn_detached` finds no sandbox yet and records the tombstone.

        The fake's `create` has no await gap, so the race is reproduced by calling `terminate` from inside `create`.
        """
        transport = await make_transport()
        name = vm_name(JOB_ID)
        real_create = fake_sdk.create
        created_handles: list[FakeSandbox] = []

        async def _create_with_concurrent_cancel(
            create_name: str, **kwargs: Any
        ) -> FakeSandbox:
            assert await transport.terminate(JOB_ID, WORKDIR) is False
            handle = await real_create(create_name, **kwargs)
            created_handles.append(handle)
            return handle

        monkeypatch.setattr(fake_sdk, "create", _create_with_concurrent_cancel)

        with pytest.raises(LaunchError, match="cancelled while its VM was starting"):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        # Destroyed and never handed off to the wrapper launch.
        [handle] = created_handles
        assert handle.shell_calls == []
        assert handle.detached is False
        assert name not in fake_sdk.handles
        assert JOB_ID not in transport._cancelled_during_launch

    async def test_spawn_detached_without_a_prior_terminate_is_unaffected(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        transport = await make_transport()
        name = vm_name(JOB_ID)

        await transport.spawn_detached(
            str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
        )

        handle = fake_sdk.handles[name]
        assert handle.detached is True
        assert len(handle.shell_calls) == 1

    async def test_terminate_on_a_live_sandbox_does_not_affect_a_later_spawn(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        """A `terminate` that finds a live sandbox must not poison a later relaunch of the same job id."""
        transport = await make_transport()
        name = vm_name(JOB_ID)
        _seed(fake_sdk, name=name, status=SandboxStatus.RUNNING)

        assert await transport.terminate(JOB_ID, WORKDIR) is True
        # Simulate the sandbox having exited and been released, then relaunch.
        del fake_sdk.handles[name]

        await transport.spawn_detached(
            str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
        )

        handle = fake_sdk.handles[name]
        assert handle.detached is True

    async def test_runner_busy_at_the_cap_still_clears_a_concurrent_tombstone(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """`RunnerBusyError` skips the post-create tombstone check, so it must discard the tombstone itself or the set entry leaks."""
        transport = await make_transport(max_vms=1)
        _seed(
            fake_sdk,
            name="run-other",
            status=SandboxStatus.RUNNING,
            labels={LABEL_KIND: "run"},
        )
        real_names = host_module.live_vm_names

        async def _names_with_concurrent_cancel() -> set[str]:
            assert await transport.terminate(JOB_ID, WORKDIR) is False
            return await real_names()

        monkeypatch.setattr(host_module, "live_vm_names", _names_with_concurrent_cancel)

        with pytest.raises(RunnerBusyError):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        assert JOB_ID not in transport._cancelled_during_launch

    async def test_full_cap_raises_runner_busy_and_never_creates_a_vm(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
    ) -> None:
        """A call VM holds a slot of the same cap, so a run spawn answers busy."""
        _seed(
            fake_sdk,
            name="call-other",
            status=SandboxStatus.RUNNING,
            labels={LABEL_KIND: "call"},
        )
        transport = await make_transport(max_vms=1)

        with pytest.raises(RunnerBusyError):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        assert fake_sdk.create_calls == []

    async def test_generic_create_error_still_clears_a_concurrent_tombstone(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The `_create_vm` `MicrosandboxError` handler skips the tombstone check too, so it must discard the tombstone itself."""
        transport = await make_transport()
        real_create = fake_sdk.create

        async def _create_with_concurrent_cancel(
            name: str, **kwargs: Any
        ) -> FakeSandbox:
            assert await transport.terminate(JOB_ID, WORKDIR) is False
            return await real_create(name, **kwargs)

        fake_sdk.create_error = MicrosandboxError
        monkeypatch.setattr(fake_sdk, "create", _create_with_concurrent_cancel)

        with pytest.raises(LaunchError, match="The run VM failed to start"):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        assert JOB_ID not in transport._cancelled_during_launch


class TestRelease:
    async def test_clears_a_recorded_tombstone(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        """`release` bounds `_cancelled_during_launch`, so a tombstone no `spawn_detached` consumed does not live forever."""
        transport = await make_transport()
        await transport.terminate(JOB_ID, WORKDIR)
        assert JOB_ID in transport._cancelled_during_launch

        await transport.release(JOB_ID, WORKDIR)

        assert JOB_ID not in transport._cancelled_during_launch

    async def test_destroys_and_removes_shadow_dir(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        transport = await make_transport()
        name = vm_name(JOB_ID)
        handle = _seed(fake_sdk, name=name, status=SandboxStatus.STOPPED)
        shadow_root = transport_module._shadow_root(JOB_ID)
        shadow_root.mkdir(parents=True, exist_ok=True)
        (shadow_root / "marker").write_text("x")

        await transport.release(JOB_ID, WORKDIR)

        assert handle.destroy_calls == 1
        assert not shadow_root.exists()

    async def test_swallows_a_not_found(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK
    ) -> None:
        transport = await make_transport()
        await transport.release(JOB_ID, WORKDIR)

    async def test_swallows_a_microsandbox_error_from_destroy_with_a_warning(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        transport = await make_transport()
        name = vm_name(JOB_ID)
        seeded = _seed(fake_sdk, name=name, status=SandboxStatus.STOPPED)
        seeded.destroy_error = MicrosandboxError("destroy failed")

        with caplog.at_level(logging.WARNING):
            await transport.release(JOB_ID, WORKDIR)  # must not raise

        [record] = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert record.job_id == JOB_ID
        assert record.exc_info is not None


class TestUsage:
    async def _spawn(self, transport: MicroVMTransport, tmp_path: Path) -> str:
        workdir = str(tmp_path)
        await transport.spawn_detached(
            str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=workdir
        )
        return workdir

    async def test_reports_cpus_times_seconds_while_running(
        self,
        make_transport: MakeTransport,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        transport = await make_transport()
        clock = [1000.0]
        monkeypatch.setattr(transport_module.time, "time", lambda: clock[0])
        workdir = await self._spawn(transport, tmp_path)
        cpus = transport._host.settings.resolved_run_cpus
        clock[0] = 1090.0

        [sample] = await transport.usage(JOB_ID, workdir)

        assert sample == UsageSample(
            job_id="vm", unit="core_second", quantity=cpus * 90.0, watermark=90.0
        )

    async def test_is_fixed_after_release(
        self,
        make_transport: MakeTransport,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        transport = await make_transport()
        clock = [1000.0]
        monkeypatch.setattr(transport_module.time, "time", lambda: clock[0])
        workdir = await self._spawn(transport, tmp_path)
        clock[0] = 1060.0
        await transport.release(JOB_ID, workdir)
        clock[0] = 5000.0

        [sample] = await transport.usage(JOB_ID, workdir, final=True)

        assert sample.watermark == 60.0

    async def test_first_stop_wins(
        self,
        make_transport: MakeTransport,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        transport = await make_transport()
        clock = [1000.0]
        monkeypatch.setattr(transport_module.time, "time", lambda: clock[0])
        workdir = await self._spawn(transport, tmp_path)
        clock[0] = 1030.0
        await transport.terminate(JOB_ID, workdir)
        clock[0] = 1500.0
        await transport.release(JOB_ID, workdir)

        [sample] = await transport.usage(JOB_ID, workdir)

        assert sample.watermark == 30.0

    async def test_ends_at_the_exit_file_of_a_run_that_exited_on_its_own(
        self,
        make_transport: MakeTransport,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        transport = await make_transport()
        clock = [1000.0]
        monkeypatch.setattr(transport_module.time, "time", lambda: clock[0])
        workdir = await self._spawn(transport, tmp_path)
        exit_file = Path(control.control_file(workdir, JOB_ID, control.EXIT_FILE))
        exit_file.write_text("0\n")
        os.utime(exit_file, (1045.0, 1045.0))
        clock[0] = 9000.0

        [sample] = await transport.usage(JOB_ID, workdir, final=True)
        await transport.release(JOB_ID, workdir)
        [after_release] = await transport.usage(JOB_ID, workdir, final=True)

        assert sample.watermark == 45.0
        assert after_release.watermark == 45.0

    async def test_a_stop_before_the_exit_file_wins(
        self,
        make_transport: MakeTransport,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        transport = await make_transport()
        clock = [1000.0]
        monkeypatch.setattr(transport_module.time, "time", lambda: clock[0])
        workdir = await self._spawn(transport, tmp_path)
        clock[0] = 1020.0
        await transport.terminate(JOB_ID, workdir)
        exit_file = Path(control.control_file(workdir, JOB_ID, control.EXIT_FILE))
        exit_file.write_text("143\n")
        os.utime(exit_file, (1025.0, 1025.0))

        [sample] = await transport.usage(JOB_ID, workdir)

        assert sample.watermark == 20.0

    async def test_empty_without_a_control_file(
        self, make_transport: MakeTransport, tmp_path: Path
    ) -> None:
        transport = await make_transport()

        assert await transport.usage(JOB_ID, str(tmp_path)) == []

    @pytest.mark.parametrize("content", ["", "{not json", "[1]", "{}"])
    async def test_corrupt_control_file_raises(
        self, make_transport: MakeTransport, tmp_path: Path, content: str
    ) -> None:
        transport = await make_transport()
        workdir = await self._spawn(transport, tmp_path)
        path = control.control_file(workdir, JOB_ID, "vm.json")
        Path(path).write_text(content)

        with pytest.raises(ValueError, match=r"(?s)."):
            await transport.usage(JOB_ID, workdir)
        with pytest.raises(ValueError, match=r"(?s)."):
            await transport.terminate(JOB_ID, workdir)

    async def test_usage_waits_for_a_rewrite(
        self, make_transport: MakeTransport, tmp_path: Path
    ) -> None:
        transport = await make_transport()
        workdir = await self._spawn(transport, tmp_path)

        async with transport._span_lock:
            task = asyncio.create_task(transport.usage(JOB_ID, workdir))
            await async_wait_for(
                lambda: True if transport._span_lock._waiters else None,
                timeout=5,
                interval=0,
                message="usage never queued on the span lock",
            )
            assert not task.done()
        assert len(await task) == 1


class TestStartSweep:
    async def test_destroys_a_stopped_sandbox(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
    ) -> None:
        name = "run-old"
        handle = _seed(
            fake_sdk,
            name=name,
            status=SandboxStatus.STOPPED,
            labels={
                LABEL_KIND: "run",
                LABEL_JOB: "old",
                LABEL_WORKDIR: "/work/old",
            },
        )
        transport = await make_transport()

        await transport.start()

        assert handle.destroy_calls == 1
        assert name not in fake_sdk.handles

    async def test_stops_and_destroys_an_orphan_with_no_run_script(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        workdir = tmp_path / "work"
        workdir.mkdir()
        name = "run-orphan"
        handle = _seed(
            fake_sdk,
            name=name,
            status=SandboxStatus.RUNNING,
            labels={
                LABEL_KIND: "run",
                LABEL_JOB: "orphan",
                LABEL_WORKDIR: str(workdir),
            },
        )
        transport = await make_transport()

        await transport.start()

        assert handle.stop_calls == 1
        assert handle.destroy_calls == 1
        assert name not in fake_sdk.handles

    async def test_destroys_an_orphan_whose_stop_times_out(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        workdir = tmp_path / "work"
        workdir.mkdir()
        name = "run-orphan"
        handle = _seed(
            fake_sdk,
            name=name,
            status=SandboxStatus.RUNNING,
            labels={
                LABEL_KIND: "run",
                LABEL_JOB: "orphan",
                LABEL_WORKDIR: str(workdir),
            },
        )

        handle.stop_error = StopTimeoutError(name)
        transport = await make_transport()

        await transport.start()

        assert handle.destroy_calls == 1
        assert name not in fake_sdk.handles

    async def test_keeps_a_sandbox_with_a_live_control_dir(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        workdir = tmp_path / "work"
        job_id = "live"
        ctl = Path(str(control.control_dir(str(workdir), job_id)))
        ctl.mkdir(parents=True)
        (ctl / control.RUN_SCRIPT).write_text("#!/bin/bash\n")
        name = f"run-{job_id}"
        handle = _seed(
            fake_sdk,
            name=name,
            status=SandboxStatus.RUNNING,
            labels={
                LABEL_KIND: "run",
                LABEL_JOB: job_id,
                LABEL_WORKDIR: str(workdir),
            },
        )
        transport = await make_transport()

        await transport.start()

        assert handle.stop_calls == 0
        assert handle.destroy_calls == 0
        assert name in fake_sdk.handles

    async def test_falls_back_to_name_suffix_and_workdir_key_when_labels_absent(
        self, make_transport: MakeTransport, fake_sdk: FakeSandboxSDK, tmp_path: Path
    ) -> None:
        """Only `LABEL_KIND` is set, so the job id and workdir come from the name's `run-` suffix and `config()["workdir"]`."""
        workdir = tmp_path / "work"
        job_id = "nolabels"
        ctl = Path(str(control.control_dir(str(workdir), job_id)))
        ctl.mkdir(parents=True)
        (ctl / control.RUN_SCRIPT).write_text("#!/bin/bash\n")
        name = f"run-{job_id}"
        handle = _seed(
            fake_sdk,
            name=name,
            status=SandboxStatus.RUNNING,
            labels={LABEL_KIND: "run"},
            workdir=str(workdir),
        )
        transport = await make_transport()

        await transport.start()

        assert handle.stop_calls == 0
        assert handle.destroy_calls == 0
        assert name in fake_sdk.handles


def test_is_a_local_files_sibling_defining_none_of_its_names() -> None:
    assert issubclass(MicroVMTransport, LocalFiles)
    assert not issubclass(MicroVMTransport, ProcessTransport)
    own = set(vars(MicroVMTransport)) & set(vars(LocalFiles))
    assert {n for n in own if not n.startswith(("__", "_abc"))} == set()


class TestPagination:
    async def test_sweep_walks_every_page(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
    ) -> None:
        fake_sdk.page_size = 1
        for i in range(3):
            name = f"run-old-{i}"
            _seed(
                fake_sdk,
                name=name,
                status=SandboxStatus.STOPPED,
                labels={LABEL_KIND: "run"},
            )
        transport = await make_transport()

        await transport.start()

        # All three handles were destroyed, so the sweep read past the first page.
        assert fake_sdk.handles == {}
        assert len(fake_sdk.list_with_cursors) >= 3

    async def test_count_live_sandboxes_walks_every_page(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
    ) -> None:
        """`max_vms=3` over three live sandboxes, one per page, so the cap only fires if `live_vm_names` totals every page."""
        fake_sdk.page_size = 1
        for i in range(3):
            name = f"run-other-{i}"
            _seed(
                fake_sdk,
                name=name,
                status=SandboxStatus.RUNNING,
                labels={LABEL_KIND: "run"},
            )
        transport = await make_transport(max_vms=3)

        with pytest.raises(RunnerBusyError):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )


class TestHostSeam:
    async def test_start_makes_no_sandbox_create_and_no_image_call(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        fake_image: FakeImage,
    ) -> None:
        transport = await make_transport()
        fake_image.get_calls.clear()
        fake_image.oci_calls.clear()
        fake_image.load_calls.clear()

        await transport.start()

        assert fake_sdk.create_calls == []
        assert (fake_image.get_calls, fake_image.oci_calls, fake_image.load_calls) == (
            [],
            [],
            [],
        )

    async def test_spawn_detached_reserves_a_slot_until_the_detach(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        transport = await make_transport(max_vms=2)
        name = vm_name(JOB_ID)
        reserved_at_shell: list[dict[str, int]] = []
        real_shell = FakeSandbox.shell

        async def _spy_shell(self: FakeSandbox, *args: Any, **kwargs: Any) -> None:
            reserved_at_shell.append(dict(transport._host.cap._reserved))
            await real_shell(self, *args, **kwargs)

        monkeypatch.setattr(FakeSandbox, "shell", _spy_shell)
        await transport.spawn_detached(
            str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
        )

        assert reserved_at_shell == [{name: 1}]
        assert fake_sdk.handles[name].detached is True
        assert transport._host.cap._reserved == {}

    async def test_a_failed_launch_releases_the_slot(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
    ) -> None:
        transport = await make_transport()
        fake_sdk.shell_error = MicrosandboxError("shell failed")

        with pytest.raises(LaunchError):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        assert transport._host.cap._reserved == {}

    async def test_a_cancel_during_the_wrapper_launch_releases_the_slot(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
    ) -> None:
        transport = await make_transport()
        fake_sdk.shell_error = asyncio.CancelledError()

        with pytest.raises(asyncio.CancelledError):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        assert transport._host.cap._reserved == {}
        assert vm_name(JOB_ID) not in fake_sdk.handles

    @pytest.mark.parametrize(
        "error", [MicrosandboxError("detach failed"), asyncio.CancelledError()]
    )
    async def test_a_failed_detach_destroys_the_vm_and_releases_the_slot(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
        error: BaseException,
    ) -> None:
        transport = await make_transport()
        fake_sdk.detach_error = error

        with pytest.raises(type(error)):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        assert transport._host.cap._reserved == {}
        assert vm_name(JOB_ID) not in fake_sdk.handles

    async def test_a_full_cap_raises_busy_without_creating(
        self,
        make_transport: MakeTransport,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
    ) -> None:
        transport = await make_transport(max_vms=1)
        await transport._host.cap.reserve("held", wait=0, busy=RunnerBusyError)

        with pytest.raises(RunnerBusyError):
            await transport.spawn_detached(
                str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
            )

        assert fake_sdk.create_calls == []
        assert transport._host.cap._reserved == {"held": 1}

    async def test_vm_health_is_the_hosts(
        self, make_transport: MakeTransport, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(
            "runner.vm.host._read_meminfo", lambda: "MemTotal: 65536000 kB\n"
        )
        transport = await make_transport(max_vms=3)

        assert transport.vm_health() == transport._host.health()
        assert transport.vm_health().max_vms == 3
        assert transport.vm_health().image_digest == "sha256:deadbeef"

    async def test_the_shadow_root_stays_the_transports_after_a_spawn(
        self,
        started_host: VmHost,
        fake_sdk: FakeSandboxSDK,
        tmp_path: Path,
    ) -> None:
        del fake_sdk
        config = RunnerConfig(local_runtime="microvm", pixi=started_host.pixi)
        transport = MicroVMTransport(config, started_host)

        await transport.spawn_detached(
            str(tmp_path / "run.sh"), job_id=JOB_ID, workdir=WORKDIR
        )

        assert transport_module._shadow_root(JOB_ID).is_dir()
        await transport.release(JOB_ID, WORKDIR)
        assert not transport_module._shadow_root(JOB_ID).exists()
