"""Unit tests for `runner.vm.handle`, built through `VmHost` over the fake SDK."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

import pytest
from microsandbox import (
    ExecEventType,
    MicrosandboxError,
    SandboxStatus,
    StopTimeoutError,
)

from runner.errors import VmBusyError
from runner.vm.handle import VmExec
from runner.vm.host import KIND_CALL, KIND_RUN, LABEL_KIND, VmCap, VmHost
from runner.vm.mounts import STOP_TIMEOUT
from tests.runner.vm.fake_sdk import FakeExecEvent, FakeSandboxSDK

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from runner.exechost.settings import VmSettings
    from runner.vm.handle import Vm


@pytest.fixture
async def host(
    fake_sdk: FakeSandboxSDK, vm_settings: Callable[..., VmSettings]
) -> VmHost:
    vm_host = VmHost(vm_settings(), VmCap(2, 0.0))
    await vm_host.start()
    fake_sdk.create_calls.clear()
    return vm_host


async def _create(
    host: VmHost,
    name: str = "call-a",
    *,
    shadow_root: Path | None = None,
    labels: dict[str, str] | None = None,
) -> Vm:
    return await host.create(
        name,
        "tool",
        workdir="/work",
        mounts={},
        ephemeral=True,
        detached=False,
        labels=labels if labels is not None else {LABEL_KIND: KIND_CALL},
        max_duration=60,
        shadow_root=shadow_root,
        busy=VmBusyError,
        wait=0,
    )


def _shadow(tmp_path: Path) -> Path:
    shadow = tmp_path / "shadow"
    (shadow / "app_dir").mkdir(parents=True)
    return shadow


async def test_destroy_releases_the_slot_and_removes_the_shadow_root(
    host: VmHost, fake_sdk: FakeSandboxSDK, tmp_path: Path
) -> None:
    shadow = _shadow(tmp_path)
    vm = await _create(host, shadow_root=shadow)
    handle = fake_sdk.handles["call-a"]
    assert host.cap._reserved == {"call-a": 1}

    await vm.destroy(force=True)

    assert host.cap._reserved == {}
    assert not shadow.exists()
    assert handle.destroy_kwargs == [{"force": True, "timeout": STOP_TIMEOUT}]
    assert vm.status == SandboxStatus.STOPPED
    assert vm.live is False


async def test_destroy_still_releases_and_cleans_up_when_the_sdk_raises(
    host: VmHost, fake_sdk: FakeSandboxSDK, tmp_path: Path
) -> None:
    shadow = _shadow(tmp_path)
    vm = await _create(host, shadow_root=shadow)
    fake_sdk.handles["call-a"].destroy_error = MicrosandboxError("boom")

    with pytest.raises(MicrosandboxError, match="boom"):
        await vm.destroy(force=True)

    assert host.cap._reserved == {}
    assert not shadow.exists()


async def test_destroy_logs_a_shadow_root_removal_failure_and_does_not_retry(
    host: VmHost,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    shadow = _shadow(tmp_path)
    vm = await _create(host, shadow_root=shadow)
    calls: list[Path] = []

    def _refuse(path: Path) -> None:
        calls.append(path)
        raise PermissionError("denied")

    monkeypatch.setattr("runner.vm.handle.shutil.rmtree", _refuse)

    with caplog.at_level(logging.WARNING, logger="runner.vm.handle"):
        await vm.destroy(force=True)
        await vm.destroy(force=True)

    assert calls == [shadow]
    assert vm.shadow_root is None
    [record] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert record.exc_info is not None
    assert record.vm == "call-a"  # type: ignore[attr-defined]


async def test_a_looked_up_vm_refuses_exec_shell_fs_and_detach(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    await fake_sdk.create("run-x", labels={LABEL_KIND: KIND_RUN}, workdir="/w")
    vm = await host.get("run-x")
    assert vm is not None

    with pytest.raises(TypeError, match="looked up"):
        await vm.exec_stream("true", [], cwd="/w", timeout=1)
    with pytest.raises(TypeError, match="looked up"):
        await vm.shell("true", cwd="/w", timeout=1)
    with pytest.raises(TypeError, match="looked up"):
        await vm.write_text("/w/a", "x")
    with pytest.raises(TypeError, match="looked up"):
        await vm.detach()


async def test_destroy_twice_releases_the_slot_once(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    del fake_sdk
    vm = await _create(host)
    await host.cap.reserve("call-a", wait=0, busy=VmBusyError)

    await vm.destroy(force=True)
    await vm.destroy(force=True)

    assert host.cap._reserved == {"call-a": 1}


async def test_detach_releases_the_slot_and_detaches_the_sandbox(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    vm = await _create(host)

    await vm.detach()

    assert fake_sdk.handles["call-a"].detached is True
    assert host.cap._reserved == {}
    await vm.destroy(force=True)
    assert host.cap._reserved == {}


async def test_a_looked_up_vm_releases_nothing_on_destroy(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    await fake_sdk.create("run-x", labels={LABEL_KIND: KIND_RUN}, workdir="/w")
    await host.cap.reserve("other", wait=0, busy=VmBusyError)
    vm = await host.get("run-x")
    assert vm is not None

    await vm.destroy(force=True)

    assert host.cap._reserved == {"other": 1}
    assert "run-x" not in fake_sdk.handles


async def test_a_looked_up_vm_reads_status_labels_and_workdir_from_the_handle(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    labels = {LABEL_KIND: KIND_RUN, "pypsa-app.job": "j"}
    handle = await fake_sdk.create("run-j", labels=labels, workdir="/w/j")
    handle.vm_status = SandboxStatus.CRASHED

    vm = await host.get("run-j")

    assert vm is not None
    assert vm.name == "run-j"
    assert vm.labels == labels
    assert vm.workdir == "/w/j"
    assert vm.status == SandboxStatus.CRASHED
    assert vm.live is False
    assert vm.shadow_root is None


async def test_a_created_vm_reports_running_until_its_own_stop(
    host: VmHost, fake_sdk: FakeSandboxSDK, tmp_path: Path
) -> None:
    shadow = _shadow(tmp_path)
    vm = await _create(host, shadow_root=shadow)
    assert not hasattr(fake_sdk.handles["call-a"], "status")

    assert vm.status == SandboxStatus.RUNNING
    assert vm.live is True
    assert vm.labels == {LABEL_KIND: KIND_CALL}
    assert vm.workdir == "/work"
    assert vm.shadow_root == shadow

    await vm.stop(timeout=5)

    assert vm.status == SandboxStatus.STOPPED
    assert vm.live is False


async def test_a_stop_that_raises_leaves_the_vm_running(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    vm = await _create(host)
    fake_sdk.handles["call-a"].stop_error = StopTimeoutError("slow")

    with pytest.raises(StopTimeoutError):
        await vm.stop(timeout=5)

    assert vm.live is True


async def test_kill_marks_the_vm_stopped(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    vm = await _create(host)

    await vm.kill(timeout=5)

    assert fake_sdk.handles["call-a"].kill_calls == 1
    assert vm.live is False


async def test_exec_stream_returns_a_vm_exec_over_the_handles_events(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    fake_sdk.exec_events = [
        FakeExecEvent(ExecEventType.STDOUT, data=b"hi\n"),
        FakeExecEvent(ExecEventType.EXITED, code=0),
    ]
    vm = await _create(host)

    run = await vm.exec_stream("echo", ["hi"], cwd="/work", timeout=30)

    assert isinstance(run, VmExec)
    events = [event async for event in run]
    assert [(e.event_type, e.data, e.code) for e in events] == [
        (ExecEventType.STDOUT, b"hi\n", None),
        (ExecEventType.EXITED, None, 0),
    ]
    [call] = fake_sdk.handles["call-a"].exec_calls
    assert (call["cmd"], call["args"], call["cwd"], call["timeout"]) == (
        "echo",
        ["hi"],
        "/work",
        30,
    )


async def test_vm_exec_kill_reaches_the_sdk_handle(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    vm = await _create(host)
    run = await vm.exec_stream("/bin/sh", ["-c", "exit 0"], cwd="/work", timeout=30)

    await run.kill()

    assert fake_sdk.handles["call-a"].exec_handles[0].kill_calls == 1


async def test_exec_start_failure_propagates_the_sdk_error(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    vm = await _create(host)
    fake_sdk.exec_error = MicrosandboxError("no exec")

    with pytest.raises(MicrosandboxError, match="no exec"):
        await vm.exec_stream("/bin/sh", [], cwd="/work", timeout=30)


async def test_shell_mkdir_and_write_text_reach_the_guest(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    vm = await _create(host)

    await vm.shell("true", cwd="/work", timeout=30)
    await vm.mkdir("/work/sub")
    await vm.write_text("/work/sub/a.txt", "text")

    handle = fake_sdk.handles["call-a"]
    assert handle.shell_calls == [{"command": "true", "cwd": "/work", "timeout": 30}]
    assert handle.log == [
        ("mkdir", "/work/sub"),
        ("write", "/work/sub/a.txt", b"text"),
    ]


async def test_a_refused_write_raises_the_sdk_error(
    host: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    fake_sdk.fail_writes = True
    vm = await _create(host)

    with pytest.raises(MicrosandboxError, match="refused"):
        await vm.write_text("/work/a.txt", "text")
