"""Unit tests for `runner.vm.host`, over the fake SDK."""

from __future__ import annotations

import asyncio
import os
import stat
import time
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

import pytest
from microsandbox import (
    MicrosandboxError,
    PullPolicy,
    RootDisk,
    SandboxAlreadyExistsError,
    SandboxStatus,
    SecurityProfile,
)

from runner.errors import RunnerBusyError, VmBusyError, VmHostError, VmImageError
from runner.vm import host
from runner.vm.host import (
    GUEST_LOADED_TAG,
    KERNEL_FLOOR,
    KIND_CALL,
    KIND_RUN,
    LABEL_JOB,
    LABEL_KIND,
    LABEL_WORKDIR,
    VmCap,
    VmHost,
    check_vm_host,
    host_memory_mib,
    kernel_version,
    kvm_available,
)
from runner.vm.image import PROBE_CPUS, PROBE_MEMORY_MIB
from tests.support.waiting import async_wait_for

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable
    from pathlib import Path

    from runner.exechost.settings import VmSettings
    from tests.support.fakes.sdk import FakeImage, FakeSandboxSDK


def test_kvm_unavailable_for_missing_device(tmp_path: Path) -> None:
    assert kvm_available(tmp_path / "no-such-device") is False


def test_kvm_unavailable_for_a_read_only_device(tmp_path: Path) -> None:
    device = tmp_path / "kvm"
    device.write_text("")
    device.chmod(stat.S_IRUSR)
    if os.access(device, os.R_OK | os.W_OK):
        pytest.skip("root reads and writes past file modes")

    assert kvm_available(device) is False


def test_kvm_unavailable_for_a_path_that_cannot_be_opened_read_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`kvm_available` also attempts a real open, since `os.access` can pass where it is refused."""
    device = tmp_path / "kvm"
    device.write_text("")
    device.chmod(stat.S_IRUSR | stat.S_IWUSR)

    def refuse(path: object, flags: int, *args: object) -> int:
        raise PermissionError(path)

    monkeypatch.setattr("runner.vm.host.os.open", refuse)

    assert kvm_available(device) is False


def test_kvm_available_for_readable_writable_file(tmp_path: Path) -> None:
    device = tmp_path / "kvm"
    device.write_text("")
    device.chmod(stat.S_IRUSR | stat.S_IWUSR)

    assert kvm_available(device) is True


def test_kernel_version_parses_major_minor() -> None:
    assert kernel_version("5.6.0-arch1") == (5, 6)


def test_kernel_version_below_floor_is_detected() -> None:
    assert kernel_version("4.19.0") < KERNEL_FLOOR


def test_check_vm_host_raises_kvm_message_for_missing_device(tmp_path: Path) -> None:
    with pytest.raises(
        VmHostError, match=r"^KVM device .* is missing or not accessible$"
    ):
        check_vm_host(tmp_path / "no-such-device")


def test_check_vm_host_raises_kernel_message_for_old_kernel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    device = tmp_path / "kvm"
    device.write_text("")
    device.chmod(stat.S_IRUSR | stat.S_IWUSR)
    monkeypatch.setattr(
        "runner.vm.host.kernel_version", lambda: kernel_version("5.4.0")
    )

    with pytest.raises(VmHostError, match=r"^kernel 5\.4 is older than 5\.6$"):
        check_vm_host(device)


def test_host_memory_mib_parses_mem_total_from_meminfo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = "MemTotal:       65536000 kB\nMemFree:         1234000 kB\n"
    monkeypatch.setattr("runner.vm.host._read_meminfo", lambda: fixture)

    assert host_memory_mib() == 64000


class _Handle:
    def __init__(self, name: str, status: Any) -> None:
        self.name = name
        self.status = status


class _Page:
    def __init__(self, sandboxes: list[_Handle], next_cursor: str | None) -> None:
        self.sandboxes = sandboxes
        self.next_cursor = next_cursor


class _ListSdk:
    """`Sandbox.list_with` over a fixed table, one page per handle."""

    def __init__(self, by_kind: dict[str, list[_Handle]]) -> None:
        self.by_kind = by_kind

    async def list_with(
        self, *, cursor: str | None = None, labels: dict[str, str]
    ) -> _Page:
        handles = self.by_kind.get(labels[LABEL_KIND], [])
        index = int(cursor or 0)
        more = index + 1 < len(handles)
        return _Page(handles[index : index + 1], str(index + 1) if more else None)


def _live(name: str) -> _Handle:
    return _Handle(name, SandboxStatus.RUNNING)


async def test_live_vm_names_covers_both_kinds_and_skips_dead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stopped = _Handle("run-dead", SandboxStatus.STOPPED)
    sdk = _ListSdk(
        {
            "run": [_live("run-a"), _live("run-b"), stopped],
            "call": [_live("call-a")],
        }
    )
    monkeypatch.setattr(host, "Sandbox", sdk)

    assert await host.live_vm_names() == {"run-a", "run-b", "call-a"}


def _fake_live(monkeypatch: pytest.MonkeyPatch, live: set[str]) -> list[set[str]]:
    """Make `live_vm_names` answer the (mutable) `live` set, recording each answer."""
    answers: list[set[str]] = []

    async def _names() -> set[str]:
        answers.append(set(live))
        return set(live)

    monkeypatch.setattr(host, "live_vm_names", _names)
    return answers


@asynccontextmanager
async def _held(
    cap: VmCap, name: str, *, busy: type[Exception] = VmBusyError, wait: float = 0
) -> AsyncIterator[None]:
    """`reserve` then `release` in a finally, the halves a call holds around its VM."""
    await cap.reserve(name, wait=wait, busy=busy)
    try:
        yield
    finally:
        cap.release(name)


async def test_full_cap_raises_the_error_its_caller_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_live(monkeypatch, set())
    cap = VmCap(1, 0.0)

    async with _held(cap, "run-a"):
        with pytest.raises(RunnerBusyError, match="All VM slots are busy"):
            await cap.reserve("run-b", wait=0, busy=RunnerBusyError)
        with pytest.raises(VmBusyError):
            await cap.reserve("run-c", wait=0, busy=VmBusyError)


async def test_cap_admits_up_to_max_counting_in_flight_reservations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_live(monkeypatch, set())
    cap = VmCap(2, 0.0)

    async with _held(cap, "run-a"), _held(cap, "call-b"):
        with pytest.raises(VmBusyError):
            await cap.reserve("call-c", wait=0, busy=VmBusyError)
    async with _held(cap, "run-d"):
        pass


async def test_cap_counts_other_live_vms_against_max(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_live(monkeypatch, {"run-other"})
    cap = VmCap(2, 0.0)

    async with _held(cap, "run-a"):
        with pytest.raises(VmBusyError):
            await cap.reserve("run-b", wait=0, busy=VmBusyError)


async def test_holder_whose_vm_is_live_is_not_double_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live: set[str] = set()
    _fake_live(monkeypatch, live)
    cap = VmCap(3, 0.0)

    async with _held(cap, "call-1"), _held(cap, "call-2"), _held(cap, "call-3"):
        live.update({"call-1", "call-2", "call-3"})
        with pytest.raises(VmBusyError):
            await cap.reserve("call-4", wait=0, busy=VmBusyError)


async def test_holders_with_live_vms_do_not_block_later_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live: set[str] = set()
    _fake_live(monkeypatch, live)
    cap = VmCap(2, 0.0)

    async with _held(cap, "call-1"):
        live.add("call-1")
        async with _held(cap, "call-2"):
            live.add("call-2")


async def test_full_cap_with_zero_wait_raises_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_live(monkeypatch, {"run-other"})
    cap = VmCap(1, 30.0)

    start = time.monotonic()
    with pytest.raises(VmBusyError):
        await cap.reserve("run-a", wait=0, busy=VmBusyError)
    assert time.monotonic() - start < 1


async def test_slot_freed_during_wait_admits_the_waiter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = {"run-other"}
    answers = _fake_live(monkeypatch, live)
    cap = VmCap(1, 5.0)

    async def _free_later() -> None:
        # Free the slot only once the waiter has seen it taken.
        await async_wait_for(lambda: answers or None, timeout=5.0, interval=0.01)
        live.clear()

    freer = asyncio.create_task(_free_later())
    async with _held(cap, "call-a", wait=cap.busy_wait):
        pass
    await freer


async def test_release_in_a_finally_frees_the_slot_when_the_body_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_live(monkeypatch, set())
    cap = VmCap(1, 0.0)

    async def _fail_inside_slot() -> None:
        async with _held(cap, "run-a"):
            msg = "boom"
            raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="boom"):
        await _fail_inside_slot()
    async with _held(cap, "run-b"):
        pass


async def test_relaunch_of_an_already_live_name_is_admitted_at_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_live(monkeypatch, {"run-x"})
    cap = VmCap(1, 0.0)

    async with _held(cap, "run-x"):
        pass


async def test_name_held_twice_stays_reserved_until_the_second_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_live(monkeypatch, set())
    cap = VmCap(2, 0.0)

    await cap.reserve("run-x", wait=0, busy=VmBusyError)
    await cap.reserve("run-x", wait=0, busy=VmBusyError)
    cap.release("run-x")

    async with _held(cap, "run-y"):
        with pytest.raises(VmBusyError):
            await cap.reserve("run-z", wait=0, busy=VmBusyError)

    cap.release("run-x")
    async with _held(cap, "run-y"), _held(cap, "run-z"):
        pass


BOOT_REF = "ghcr.io/example/guest:latest"


def _host(
    vm_settings: Callable[..., VmSettings], *, max_vms: int = 2, **overrides: object
) -> VmHost:
    return VmHost(vm_settings(**overrides), VmCap(max_vms, 0.0))


async def test_start_names_kvm_when_the_device_is_missing(
    monkeypatch: pytest.MonkeyPatch,
    fake_sdk: FakeSandboxSDK,
    vm_settings: Callable[..., VmSettings],
) -> None:
    def refuse() -> None:
        msg = "KVM device /dev/kvm is missing or not accessible"
        raise VmHostError(msg)

    monkeypatch.setattr(host, "check_vm_host", refuse)

    with pytest.raises(VmHostError, match="KVM device"):
        await _host(vm_settings).start()
    assert fake_sdk.create_calls == []


async def test_start_names_the_kernel_when_it_is_too_old(
    monkeypatch: pytest.MonkeyPatch,
    fake_sdk: FakeSandboxSDK,
    vm_settings: Callable[..., VmSettings],
) -> None:
    def refuse() -> None:
        msg = "kernel 5.4 is older than 5.6"
        raise VmHostError(msg)

    monkeypatch.setattr(host, "check_vm_host", refuse)

    with pytest.raises(VmHostError, match=r"kernel 5\.4"):
        await _host(vm_settings).start()
    assert fake_sdk.create_calls == []


async def test_start_checks_pixi_before_the_image(
    fake_sdk: FakeSandboxSDK, vm_settings: Callable[..., VmSettings]
) -> None:
    with pytest.raises(VmHostError, match="VM_PIXI_DIR is required"):
        await _host(vm_settings, pixi_dir=None, image=None).start()
    assert fake_sdk.create_calls == []


async def test_start_refuses_a_missing_image(
    fake_sdk: FakeSandboxSDK, vm_settings: Callable[..., VmSettings]
) -> None:
    with pytest.raises(VmImageError, match="VM_IMAGE is required"):
        await _host(vm_settings, image=None).start()
    assert fake_sdk.create_calls == []


async def test_start_makes_one_probe_at_the_probe_size_and_minimum_rootfs(
    fake_sdk: FakeSandboxSDK,
    fake_image: FakeImage,
    vm_settings: Callable[..., VmSettings],
) -> None:
    vm_host = _host(
        vm_settings,
        tool_rootfs_mib=4096,
        dryrun_rootfs_mib=3000,
        install_rootfs_mib=2500,
        run_rootfs_mib=8192,
    )

    await vm_host.start()

    [call] = fake_sdk.create_calls
    assert call["name"].startswith("boot-probe-")
    assert call["cpus"] == PROBE_CPUS
    assert call["memory"] == PROBE_MEMORY_MIB
    assert fake_image.oci_root_disks == [RootDisk.managed(2500)]
    assert vm_host.image.ref == BOOT_REF
    assert vm_host.image.pull_policy == PullPolicy.IF_MISSING


async def test_start_loads_a_tarball_under_the_loaded_tag(
    fake_sdk: FakeSandboxSDK,
    fake_image: FakeImage,
    vm_settings: Callable[..., VmSettings],
    tmp_path: Path,
) -> None:
    tarball = tmp_path / "guest.tar"
    tarball.write_bytes(b"")
    vm_host = _host(vm_settings, image=str(tarball))

    await vm_host.start()

    assert fake_image.load_calls == [
        {"input_path": str(tarball), "tag": GUEST_LOADED_TAG}
    ]
    assert vm_host.image.ref == GUEST_LOADED_TAG
    assert vm_host.image.pull_policy == PullPolicy.NEVER
    assert len(fake_sdk.create_calls) == 1


async def test_start_reads_the_digest_after_the_probe_when_prepare_image_had_none(
    fake_sdk: FakeSandboxSDK,
    fake_image: FakeImage,
    vm_settings: Callable[..., VmSettings],
) -> None:
    del fake_sdk
    fake_image.digest = "sha256:afterboot"
    real_get = fake_image.get

    async def not_local_until_probed(reference: str) -> Any:
        fake_image.fail_get_not_found = not fake_image.get_calls
        return await real_get(reference)

    fake_image.get = not_local_until_probed  # type: ignore[method-assign]
    vm_host = _host(vm_settings)

    await vm_host.start()

    assert vm_host.image_digest == "sha256:afterboot"
    assert fake_image.get_calls == [BOOT_REF, BOOT_REF]


async def test_start_names_the_ref_when_the_probe_create_fails(
    fake_sdk: FakeSandboxSDK, vm_settings: Callable[..., VmSettings]
) -> None:
    fake_sdk.create_error = MicrosandboxError

    with pytest.raises(
        VmImageError, match=f"guest image {BOOT_REF} could not be booted"
    ):
        await _host(vm_settings).start()


async def test_start_names_the_ref_when_the_probe_exec_fails(
    fake_sdk: FakeSandboxSDK, vm_settings: Callable[..., VmSettings]
) -> None:
    fake_sdk.exec_error = MicrosandboxError("boom")

    with pytest.raises(
        VmImageError, match=f"guest image {BOOT_REF} could not be booted"
    ):
        await _host(vm_settings).start()
    assert fake_sdk.handles == {}


async def test_the_image_property_refuses_before_start(
    fake_sdk: FakeSandboxSDK, vm_settings: Callable[..., VmSettings]
) -> None:
    del fake_sdk
    with pytest.raises(VmHostError, match="has not been started"):
        _ = _host(vm_settings).image


def test_the_pixi_property_names_the_missing_setting(
    vm_settings: Callable[..., VmSettings],
) -> None:
    with pytest.raises(
        VmHostError, match=r"^VM_PIXI_DIR is required when EXEC_RUNTIME=microvm$"
    ):
        _ = _host(vm_settings, pixi_dir=None).pixi


async def test_health_before_and_after_start(
    monkeypatch: pytest.MonkeyPatch,
    fake_sdk: FakeSandboxSDK,
    vm_settings: Callable[..., VmSettings],
    tmp_path: Path,
) -> None:
    del fake_sdk
    monkeypatch.setattr(host, "host_memory_mib", lambda: 16384)
    vm_host = VmHost(
        vm_settings(run_cpus=2, run_memory_mib=2048),
        VmCap(3, 0.0),
        str(tmp_path / "legacy"),
    )
    (tmp_path / "legacy").mkdir()

    before = vm_host.health()
    await vm_host.start()
    after = vm_host.health()

    assert before.kvm_available is False
    assert before.image_digest is None
    assert after.kvm_available is True
    assert after.image_digest == "sha256:deadbeef"
    assert (after.vm_cpus, after.vm_memory_mib) == (2, 2048)
    assert (after.max_vms, after.host_memory_mib) == (3, 16384)
    assert before.view_roots == []
    assert [(s.name, s.path, s.ok) for s in after.view_roots] == [
        ("store", str(tmp_path / "store"), True),
        ("snakemake_cache", str(tmp_path / "legacy"), True),
    ]


async def test_stop_is_a_no_op(
    fake_sdk: FakeSandboxSDK, vm_settings: Callable[..., VmSettings]
) -> None:
    del fake_sdk
    vm_host = _host(vm_settings)
    await vm_host.start()

    await vm_host.stop()

    assert vm_host.image_digest == "sha256:deadbeef"


@pytest.fixture
async def started(
    fake_sdk: FakeSandboxSDK, vm_settings: Callable[..., VmSettings]
) -> VmHost:
    vm_host = _host(vm_settings, max_vms=2)
    await vm_host.start()
    fake_sdk.create_calls.clear()
    return vm_host


async def test_create_a_run_vm_records_the_slot_and_the_create_kwargs(
    started: VmHost, fake_sdk: FakeSandboxSDK, tmp_path: Path
) -> None:
    labels = {LABEL_KIND: KIND_RUN, LABEL_JOB: "j1", LABEL_WORKDIR: "/work"}
    shadow = tmp_path / "shadow"

    vm = await started.create(
        "run-j1",
        "run",
        workdir="/work",
        mounts={},
        ephemeral=False,
        detached=True,
        labels=labels,
        max_duration=3600,
        idle_timeout=120,
        shadow_root=shadow,
        busy=RunnerBusyError,
        wait=0,
    )

    [call] = fake_sdk.create_calls
    assert call["name"] == "run-j1"
    assert call["workdir"] == "/work"
    assert call["detached"] is True
    assert call["ephemeral"] is False
    assert call["labels"] == labels
    assert call["max_duration"] == 3600
    assert call["idle_timeout"] == 120
    assert call["pull_policy"] == PullPolicy.IF_MISSING
    assert call["security"] == SecurityProfile.RESTRICTED
    assert call["user"] == f"{os.getuid()}:{os.getgid()}"
    assert call["cpus"] == 2
    assert call["memory"] == 2048
    assert vm.name == "run-j1"
    assert vm.labels == labels
    assert vm.workdir == "/work"
    assert vm.shadow_root == shadow
    assert "run-j1" in started.cap._reserved


@pytest.mark.parametrize(
    ("job_class", "cpus", "memory", "env_home"),
    [("tool", 1, 512, "/tmp"), ("dryrun", 1, 512, "/home/appuser")],
)
async def test_create_sizes_each_call_class_from_its_row(
    started: VmHost,
    fake_sdk: FakeSandboxSDK,
    job_class: Any,
    cpus: int,
    memory: int,
    env_home: str,
) -> None:
    await started.create(
        f"{job_class}-1",
        job_class,
        workdir="/work",
        mounts={},
        ephemeral=True,
        detached=False,
        labels={LABEL_KIND: KIND_CALL},
        max_duration=60,
        busy=VmBusyError,
        wait=0,
    )

    [call] = fake_sdk.create_calls
    assert (call["cpus"], call["memory"]) == (cpus, memory)
    assert call["env"]["HOME"] == env_home
    assert call["ephemeral"] is True
    assert call["detached"] is False
    assert call["idle_timeout"] is None


async def test_create_at_a_full_cap_raises_busy_without_creating(
    started: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    for name in ("call-a", "call-b"):
        await started.create(
            name,
            "tool",
            workdir="/work",
            mounts={},
            ephemeral=True,
            detached=False,
            labels={LABEL_KIND: KIND_CALL},
            max_duration=None,
            busy=VmBusyError,
            wait=0,
        )
    fake_sdk.create_calls.clear()

    with pytest.raises(VmBusyError, match="All VM slots are busy"):
        await started.create(
            "call-c",
            "tool",
            workdir="/work",
            mounts={},
            ephemeral=True,
            detached=False,
            labels={LABEL_KIND: KIND_CALL},
            max_duration=None,
            busy=VmBusyError,
            wait=0,
        )

    assert fake_sdk.create_calls == []


@pytest.mark.parametrize("error", [MicrosandboxError, SandboxAlreadyExistsError])
async def test_create_releases_the_slot_when_the_sdk_create_raises(
    started: VmHost, fake_sdk: FakeSandboxSDK, error: type[BaseException]
) -> None:
    fake_sdk.create_error = error

    with pytest.raises(error):
        await started.create(
            "call-a",
            "tool",
            workdir="/work",
            mounts={},
            ephemeral=True,
            detached=False,
            labels={LABEL_KIND: KIND_CALL},
            max_duration=None,
            busy=VmBusyError,
            wait=0,
        )

    assert started.cap._reserved == {}


@pytest.mark.parametrize("failure", ["boot", "busy"])
async def test_create_removes_the_shadow_root_when_it_fails(
    started: VmHost, fake_sdk: FakeSandboxSDK, tmp_path: Path, failure: str
) -> None:
    shadow = tmp_path / "shadow"
    (shadow / "app_dir").mkdir(parents=True)
    if failure == "boot":
        fake_sdk.create_error = MicrosandboxError
        busy: type[Exception] = VmBusyError
    else:
        await started.cap.reserve("other-a", wait=0, busy=VmBusyError)
        await started.cap.reserve("other-b", wait=0, busy=VmBusyError)
        busy = VmBusyError

    with pytest.raises((MicrosandboxError, VmBusyError)):
        await started.create(
            "call-a",
            "tool",
            workdir="/work",
            mounts={},
            ephemeral=True,
            detached=False,
            labels={LABEL_KIND: KIND_CALL},
            max_duration=None,
            shadow_root=shadow,
            busy=busy,
            wait=0,
        )

    assert not shadow.exists()


async def test_attached_walks_every_page_and_includes_stopped_handles(
    started: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    fake_sdk.page_size = 1
    for i in range(3):
        handle = await fake_sdk.create(
            f"run-{i}", labels={LABEL_KIND: KIND_RUN}, workdir="/w"
        )
        handle.vm_status = SandboxStatus.STOPPED if i == 1 else SandboxStatus.RUNNING
    await fake_sdk.create("call-x", labels={LABEL_KIND: KIND_CALL})
    fake_sdk.list_with_cursors.clear()

    vms = await started.attached(KIND_RUN)

    assert [vm.name for vm in vms] == ["run-0", "run-1", "run-2"]
    assert [vm.live for vm in vms] == [True, False, True]
    assert all(vm.workdir == "/w" for vm in vms)
    assert fake_sdk.list_with_cursors == [None, "run-0", "run-1"]
    assert started.cap._reserved == {}


async def test_get_is_none_for_an_unknown_name(started: VmHost) -> None:
    assert await started.get("nope") is None


async def test_get_wraps_a_known_handle(
    started: VmHost, fake_sdk: FakeSandboxSDK
) -> None:
    await fake_sdk.create("run-a", labels={LABEL_KIND: KIND_RUN}, workdir="/w")

    vm = await started.get("run-a")

    assert vm is not None
    assert vm.name == "run-a"
    assert vm.live is True
    assert vm.labels == {LABEL_KIND: KIND_RUN}


async def test_start_refuses_when_the_store_dir_is_unset(
    fake_sdk: FakeSandboxSDK,
    vm_settings: Callable[..., VmSettings],
) -> None:
    with pytest.raises(VmHostError, match="VM_STORE_DIR"):
        await _host(vm_settings, store_dir=None).start()


async def test_start_refuses_a_failing_view_root_naming_it(
    fake_sdk: FakeSandboxSDK, vm_settings: Callable[..., VmSettings], tmp_path: Path
) -> None:
    vm = VmHost(
        vm_settings(store_dir=str(tmp_path / "gone-store")),
        VmCap(2, 0.0),
        str(tmp_path / "gone-projects" / ".snakemake-cache"),
    )

    with pytest.raises(VmHostError, match=r"gone-store.*gone-projects"):
        await vm.start()


async def test_start_creates_a_missing_legacy_cache_root(
    fake_sdk: FakeSandboxSDK,
    vm_settings: Callable[..., VmSettings],
    tmp_path: Path,
) -> None:
    del fake_sdk
    (tmp_path / "projects").mkdir()
    legacy = tmp_path / "projects" / ".snakemake-cache"
    vm_host = VmHost(vm_settings(), VmCap(2, 0.0), str(legacy))

    await vm_host.start()

    assert legacy.is_dir()
