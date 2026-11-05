"""One started `VmHost` per leg, the same `VmHost`/`Vm` operations on both.

The `fake` leg runs everywhere over `tests/support/fakes/sdk.py`, the
`kvm`-marked `real` leg runs the same cases against the SDK, so a case failing
only on `real` is a lie in the fake.
"""

from __future__ import annotations

import contextlib
import uuid
from typing import TYPE_CHECKING

import pytest
from microsandbox import ExecEventType, MicrosandboxError

from runner.errors import VmBusyError
from runner.vm.host import LABEL_KIND, VmCap, VmHost
from runner.vm.mounts import STOP_TIMEOUT
from tests.support.fakes.sdk import install_fake_sdk

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from pathlib import Path

    from microsandbox import ExecEvent

    from runner.exechost.settings import VmSettings
    from runner.vm.handle import Vm

KIND = "fidelity"
GUEST_DIR = "/tmp"


@pytest.fixture(params=["fake", pytest.param("real", marks=pytest.mark.kvm)])
async def host(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    vm_settings: Callable[..., VmSettings],
) -> VmHost:
    """A started `VmHost`, over the fake SDK or the real one."""
    if request.param == "fake":
        install_fake_sdk(monkeypatch)
        settings = vm_settings()
    else:
        guest_image: str = request.getfixturevalue("guest_image")
        sizing = {"cpus": 1, "memory_mib": 1024}
        settings = vm_settings(
            image=guest_image,
            **{
                f"{job}_{key}": value
                for job in ("tool", "dryrun", "install", "run")
                for key, value in sizing.items()
            },
        )
    (tmp_path / "pixi").mkdir(exist_ok=True)
    vm_host = VmHost(settings, VmCap(2, 0.5))
    await vm_host.start()
    return vm_host


@pytest.fixture
async def vm(host: VmHost) -> AsyncIterator[Vm]:
    """A fresh `tool` VM labelled for this suite, destroyed at teardown."""
    name = f"fidelity-{uuid.uuid4().hex[:12]}"
    created = await host.create(
        name,
        "tool",
        workdir=GUEST_DIR,
        mounts={},
        ephemeral=True,
        detached=False,
        labels={LABEL_KIND: KIND},
        max_duration=300,
        busy=VmBusyError,
        wait=5,
    )
    try:
        yield created
    finally:
        with contextlib.suppress(MicrosandboxError):
            await created.destroy(force=True)


async def _run(vm: Vm, cmd: str, args: list[str]) -> list[ExecEvent]:
    handle = await vm.exec_stream(cmd, args, cwd=GUEST_DIR, timeout=30)
    return [event async for event in handle]


async def test_a_created_vm_is_listed_by_kind_with_its_labels_and_live(
    host: VmHost, vm: Vm
) -> None:
    attached = {listed.name: listed for listed in await host.attached(KIND)}

    assert vm.name in attached
    assert attached[vm.name].labels == {LABEL_KIND: KIND}
    assert attached[vm.name].live is True


async def test_exec_stream_yields_stdout_stderr_then_the_exit_code(vm: Vm) -> None:
    events = await _run(vm, "/bin/sh", ["-c", "echo out; echo err 1>&2; exit 3"])

    stdout = b"".join(
        e.data for e in events if e.event_type == ExecEventType.STDOUT and e.data
    )
    stderr = b"".join(
        e.data for e in events if e.event_type == ExecEventType.STDERR and e.data
    )
    assert stdout == b"out\n"
    assert stderr == b"err\n"
    assert events[-1].event_type == ExecEventType.EXITED
    assert events[-1].code == 3


async def test_a_missing_binary_ends_in_a_failed_event_with_data(vm: Vm) -> None:
    events = await _run(vm, "/no/such/binary", [])

    assert events[-1].event_type == ExecEventType.FAILED
    assert events[-1].data


async def test_shell_returns_for_a_command_that_succeeds(vm: Vm) -> None:
    await vm.shell("exit 0", cwd=GUEST_DIR, timeout=30)


async def test_mkdir_then_write_text_is_read_back_by_cat(vm: Vm) -> None:
    directory = f"{GUEST_DIR}/{vm.name}"
    path = f"{directory}/note.txt"

    await vm.mkdir(directory)
    await vm.write_text(path, "hello fidelity\n")
    events = await _run(vm, "cat", [path])

    stdout = b"".join(
        e.data for e in events if e.event_type == ExecEventType.STDOUT and e.data
    )
    assert stdout == b"hello fidelity\n"
    assert events[-1].event_type == ExecEventType.EXITED
    assert events[-1].code == 0


async def test_stop_leaves_get_reporting_a_dead_or_absent_vm(
    host: VmHost, vm: Vm
) -> None:
    await vm.stop(timeout=STOP_TIMEOUT)

    found = await host.get(vm.name)
    assert found is None or found.live is False


async def test_kill_leaves_get_reporting_a_dead_or_absent_vm(
    host: VmHost, vm: Vm
) -> None:
    await vm.kill(timeout=STOP_TIMEOUT)

    found = await host.get(vm.name)
    assert found is None or found.live is False


async def test_destroy_force_removes_the_vm(host: VmHost, vm: Vm) -> None:
    await vm.destroy(force=True)

    assert await host.get(vm.name) is None
