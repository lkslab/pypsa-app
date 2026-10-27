"""Unit tests for `runner.vmlifecycle` with the microsandbox SDK monkeypatched.

They patch the names bound inside `runner.vmlifecycle`, not the `microsandbox` package.
"""

from __future__ import annotations

import asyncio
import time
from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from pathlib import Path

from microsandbox import MicrosandboxError, PullPolicy, SecurityProfile

from runner import vmlifecycle
from runner.errors import RunnerBusyError, VmBusyError, VmImageError
from runner.vmimage import PreparedImage

# --- boot_probe --------------------------------------------------------------


class _FakeProbeSandbox:
    def __init__(self, *, fail_exec: bool = False) -> None:
        self.fail_exec = fail_exec
        self.destroyed = False
        self.destroy_kwargs: dict[str, Any] = {}

    async def exec(self, cmd: str, args: list[str] | None = None) -> None:
        del cmd, args
        if self.fail_exec:
            msg = "boot probe failed"
            raise MicrosandboxError(msg)

    async def destroy(
        self,
        *,
        force: bool = False,
        timeout: float | None = None,  # noqa: ASYNC109 mirrors the SDK signature
    ) -> None:
        self.destroyed = True
        self.destroy_kwargs = {"force": force, "timeout": timeout}


class _FakeSandboxSDK:
    """Stand-in for `microsandbox.Sandbox`, recording every `create` call."""

    def __init__(self, *, fail_exec: bool = False, fail_create: bool = False) -> None:
        self.create_calls: list[dict[str, Any]] = []
        self.fail_exec = fail_exec
        self.fail_create = fail_create
        self.probe: _FakeProbeSandbox | None = None

    async def create(self, name: str, **kwargs: Any) -> _FakeProbeSandbox:
        self.create_calls.append({"name": name, **kwargs})
        if self.fail_create:
            msg = "boom"
            raise MicrosandboxError(msg)
        self.probe = _FakeProbeSandbox(fail_exec=self.fail_exec)
        return self.probe


class _FakeImageHandle:
    def __init__(self, *, manifest_digest: str | None) -> None:
        self.manifest_digest = manifest_digest


class _FakeImage:
    def __init__(self, *, digest: str | None, fail_get: bool = False) -> None:
        self.digest = digest
        self.fail_get = fail_get
        self.get_calls: list[str] = []

    def oci(self, reference: str, **kwargs: Any) -> str:
        del kwargs
        return f"oci:{reference}"

    async def get(self, reference: str) -> _FakeImageHandle:
        self.get_calls.append(reference)
        if self.fail_get:
            msg = "digest lookup failed"
            raise MicrosandboxError(msg)
        return _FakeImageHandle(manifest_digest=self.digest)


async def test_boot_probe_returns_the_input_digest_when_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sandbox = _FakeSandboxSDK()
    fake_image = _FakeImage(digest="sha256:untouched")
    monkeypatch.setattr(vmlifecycle, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlifecycle, "Image", fake_image)
    image = PreparedImage(
        ref="pypsa-app-vm:loaded",
        pull_policy=PullPolicy.NEVER,
        digest="sha256:cafe",
    )

    result = await vmlifecycle.boot_probe(image, rootfs_mib=4096)

    assert result.digest == "sha256:cafe"
    assert fake_image.get_calls == []


async def test_boot_probe_reads_the_digest_when_prepare_image_reported_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sandbox = _FakeSandboxSDK()
    fake_image = _FakeImage(digest="sha256:afterboot")
    monkeypatch.setattr(vmlifecycle, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlifecycle, "Image", fake_image)
    image = PreparedImage(
        ref="ghcr.io/example/sandbox:latest",
        pull_policy=PullPolicy.IF_MISSING,
        digest=None,
    )

    result = await vmlifecycle.boot_probe(image, rootfs_mib=4096)

    assert result.digest == "sha256:afterboot"
    assert fake_image.get_calls == ["ghcr.io/example/sandbox:latest"]


async def test_boot_probe_destroys_the_probe_even_when_exec_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sandbox = _FakeSandboxSDK(fail_exec=True)
    fake_image = _FakeImage(digest="sha256:cafe")
    monkeypatch.setattr(vmlifecycle, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlifecycle, "Image", fake_image)
    image = PreparedImage(
        ref="pypsa-app-vm:loaded",
        pull_policy=PullPolicy.NEVER,
        digest="sha256:cafe",
    )

    with pytest.raises(VmImageError):
        await vmlifecycle.boot_probe(image, rootfs_mib=4096)

    assert fake_sandbox.probe is not None
    assert fake_sandbox.probe.destroyed is True
    assert fake_sandbox.probe.destroy_kwargs == {
        "force": True,
        "timeout": vmlifecycle.STOP_TIMEOUT,
    }


async def test_boot_probe_maps_microsandbox_error_on_create_to_vm_image_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sandbox = _FakeSandboxSDK(fail_create=True)
    fake_image = _FakeImage(digest="sha256:cafe")
    monkeypatch.setattr(vmlifecycle, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlifecycle, "Image", fake_image)
    image = PreparedImage(
        ref="pypsa-app-vm:loaded", pull_policy=PullPolicy.NEVER, digest=None
    )

    with pytest.raises(
        VmImageError,
        match=r"^guest image pypsa-app-vm:loaded could not be booted: MicrosandboxError$",
    ):
        await vmlifecycle.boot_probe(image, rootfs_mib=4096)


# --- prepare_guest -------------------------------------------------------------


async def test_prepare_guest_resolves_then_boot_probes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`prepare_guest` is `prepare_image` then `boot_probe`."""
    fake_sandbox = _FakeSandboxSDK()
    fake_image = _FakeImage(digest="sha256:afterload")
    monkeypatch.setattr(vmlifecycle, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlifecycle, "Image", fake_image)

    async def fake_prepare_image(setting: str, *, loaded_tag: str) -> PreparedImage:
        assert setting == "ghcr.io/example/runner:latest"
        return PreparedImage(
            ref=loaded_tag, pull_policy=PullPolicy.IF_MISSING, digest="sha256:cafe"
        )

    monkeypatch.setattr(vmlifecycle, "prepare_image", fake_prepare_image)

    result = await vmlifecycle.prepare_guest(
        "ghcr.io/example/runner:latest",
        loaded_tag="pypsa-app-vm:loaded",
        rootfs_mib=4096,
    )

    assert result == PreparedImage(
        ref="pypsa-app-vm:loaded",
        pull_policy=PullPolicy.IF_MISSING,
        digest="sha256:cafe",
    )
    [call] = fake_sandbox.create_calls
    assert call["cpus"] == 1
    assert call["memory"] == 512


async def test_prepare_guest_propagates_a_vm_image_error_from_the_probe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sandbox = _FakeSandboxSDK(fail_create=True)
    monkeypatch.setattr(vmlifecycle, "Sandbox", fake_sandbox)

    async def fake_prepare_image(setting: str, *, loaded_tag: str) -> PreparedImage:
        del setting
        return PreparedImage(
            ref=loaded_tag, pull_policy=PullPolicy.NEVER, digest="sha256:cafe"
        )

    monkeypatch.setattr(vmlifecycle, "prepare_image", fake_prepare_image)

    with pytest.raises(VmImageError, match="could not be booted"):
        await vmlifecycle.prepare_guest(
            "/some/tarball.tar", loaded_tag="pypsa-app-vm:loaded", rootfs_mib=4096
        )


# --- create_vm -----------------------------------------------------------------


class _FakeCreateSandboxSDK:
    """Stand-in for `microsandbox.Sandbox`, only `create`."""

    def __init__(self) -> None:
        self.create_calls: list[dict[str, Any]] = []

    async def create(self, name: str, **kwargs: Any) -> str:
        self.create_calls.append({"name": name, **kwargs})
        return f"sandbox:{name}"


class _FakeImageOci:
    def oci(self, reference: str, **kwargs: Any) -> str:
        return f"oci:{reference}:{kwargs.get('root_disk')}"


def _spec(**overrides: Any) -> vmlifecycle.VmSpec:
    defaults: dict[str, Any] = {
        "image": PreparedImage(
            ref="ghcr.io/example/runner:latest",
            pull_policy=PullPolicy.IF_MISSING,
            digest="sha256:cafe",
        ),
        "cpus": 2,
        "memory_mib": 2048,
        "rootfs_mib": 8192,
        "network": "network:sentinel",
        "env": {"HOME": "/home/appuser"},
    }
    defaults.update(overrides)
    return vmlifecycle.VmSpec(**defaults)


async def test_create_vm_bakes_in_security_user_and_pull_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sandbox = _FakeCreateSandboxSDK()
    monkeypatch.setattr(vmlifecycle, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlifecycle, "Image", _FakeImageOci())
    spec = _spec()

    await vmlifecycle.create_vm(
        "my-vm",
        spec,
        workdir="/work/project",
        volumes={},
        ephemeral=True,
        max_duration=60,
    )

    [call] = fake_sandbox.create_calls
    assert call["name"] == "my-vm"
    assert call["security"] == SecurityProfile.RESTRICTED
    assert call["pull_policy"] == spec.image.pull_policy
    assert call["cpus"] == spec.cpus
    assert call["memory"] == spec.memory_mib
    assert call["network"] == spec.network
    assert call["env"] == spec.env
    assert call["workdir"] == "/work/project"
    assert call["ephemeral"] is True
    assert call["max_duration"] == 60


async def test_create_vm_user_mirrors_the_host_process_uid_gid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import os

    fake_sandbox = _FakeCreateSandboxSDK()
    monkeypatch.setattr(vmlifecycle, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlifecycle, "Image", _FakeImageOci())

    await vmlifecycle.create_vm(
        "my-vm",
        _spec(),
        workdir="/work/project",
        volumes={},
        ephemeral=True,
        max_duration=None,
    )

    [call] = fake_sandbox.create_calls
    assert call["user"] == f"{os.getuid()}:{os.getgid()}"


async def test_create_vm_image_built_with_a_managed_root_disk_sized_from_spec(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sandbox = _FakeCreateSandboxSDK()
    monkeypatch.setattr(vmlifecycle, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlifecycle, "Image", _FakeImageOci())
    spec = _spec(rootfs_mib=16384)

    await vmlifecycle.create_vm(
        "my-vm",
        spec,
        workdir="/work/project",
        volumes={},
        ephemeral=True,
        max_duration=None,
    )

    [call] = fake_sandbox.create_calls
    assert "16384" in call["image"]


async def test_create_vm_defaults_detached_labels_and_idle_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sandbox = _FakeCreateSandboxSDK()
    monkeypatch.setattr(vmlifecycle, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlifecycle, "Image", _FakeImageOci())

    await vmlifecycle.create_vm(
        "my-vm",
        _spec(),
        workdir="/work/project",
        volumes={},
        ephemeral=False,
        max_duration=None,
    )

    [call] = fake_sandbox.create_calls
    assert call["detached"] is False
    assert call["labels"] is None
    assert call["idle_timeout"] is None


async def test_create_vm_threads_detached_labels_and_idle_timeout_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sandbox = _FakeCreateSandboxSDK()
    monkeypatch.setattr(vmlifecycle, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlifecycle, "Image", _FakeImageOci())

    await vmlifecycle.create_vm(
        "my-vm",
        _spec(),
        workdir="/work/project",
        volumes={},
        ephemeral=False,
        max_duration=3600,
        detached=True,
        labels={"pypsa-app.kind": "run"},
        idle_timeout=120,
    )

    [call] = fake_sandbox.create_calls
    assert call["detached"] is True
    assert call["labels"] == {"pypsa-app.kind": "run"}
    assert call["idle_timeout"] == 120


# --- make_app_dir_shadow --------------------------------------------------------


def test_make_app_dir_shadow_creates_and_returns_the_child_dir(tmp_path: Path) -> None:
    shadow_root = tmp_path / "shadow"

    result = vmlifecycle.make_app_dir_shadow(shadow_root)

    assert result == shadow_root / "app_dir"
    assert result.is_dir()


def test_make_app_dir_shadow_is_idempotent_when_the_dir_already_exists(
    tmp_path: Path,
) -> None:
    shadow_root = tmp_path / "shadow"
    first = vmlifecycle.make_app_dir_shadow(shadow_root)

    second = vmlifecycle.make_app_dir_shadow(shadow_root)

    assert first == second
    assert second.is_dir()


# --- count_live_vms and VmCap ----------------------------------------------------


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
        handles = self.by_kind.get(labels[vmlifecycle.LABEL_KIND], [])
        index = int(cursor or 0)
        more = index + 1 < len(handles)
        return _Page(handles[index : index + 1], str(index + 1) if more else None)


def _live(name: str) -> _Handle:
    return _Handle(name, vmlifecycle.SandboxStatus.RUNNING)


async def test_live_vm_names_covers_both_kinds_and_skips_dead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stopped = _Handle("run-dead", vmlifecycle.SandboxStatus.STOPPED)
    sdk = _ListSdk(
        {
            "run": [_live("run-a"), _live("run-b"), stopped],
            "call": [_live("call-a")],
        }
    )
    monkeypatch.setattr(vmlifecycle, "Sandbox", sdk)

    assert await vmlifecycle.live_vm_names() == {"run-a", "run-b", "call-a"}


def _fake_live(monkeypatch: pytest.MonkeyPatch, live: set[str]) -> None:
    """Make `live_vm_names` answer the (mutable) `live` set."""

    async def _names() -> set[str]:
        return set(live)

    monkeypatch.setattr(vmlifecycle, "live_vm_names", _names)


async def test_full_cap_raises_the_error_its_caller_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_live(monkeypatch, set())
    cap = vmlifecycle.VmCap(1, 0.0)

    async with cap.slot("run-a", wait=0, busy=VmBusyError):
        with pytest.raises(RunnerBusyError):
            async with cap.slot("run-b", wait=0, busy=RunnerBusyError):
                pytest.fail("admitted past max_vms=1")
        with pytest.raises(VmBusyError):
            async with cap.slot("run-c", wait=0, busy=VmBusyError):
                pytest.fail("admitted past max_vms=1")


async def test_cap_admits_up_to_max_counting_in_flight_reservations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_live(monkeypatch, set())
    cap = vmlifecycle.VmCap(2, 0.0)

    async with (
        cap.slot("run-a", wait=0, busy=VmBusyError),
        cap.slot("call-b", wait=0, busy=VmBusyError),
    ):
        with pytest.raises(VmBusyError):
            async with cap.slot("call-c", wait=0, busy=VmBusyError):
                pytest.fail("a third slot was admitted past max_vms=2")
    async with cap.slot("run-d", wait=0, busy=VmBusyError):
        pass


async def test_cap_counts_other_live_vms_against_max(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_live(monkeypatch, {"run-other"})
    cap = vmlifecycle.VmCap(2, 0.0)

    async with cap.slot("run-a", wait=0, busy=VmBusyError):
        with pytest.raises(VmBusyError):
            async with cap.slot("run-b", wait=0, busy=VmBusyError):
                pytest.fail("one live VM plus one reservation fills max_vms=2")


async def test_holder_whose_vm_is_live_is_not_double_counted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live: set[str] = set()
    _fake_live(monkeypatch, live)
    cap = vmlifecycle.VmCap(3, 0.0)

    async with (
        cap.slot("call-1", wait=0, busy=VmBusyError),
        cap.slot("call-2", wait=0, busy=VmBusyError),
        cap.slot("call-3", wait=0, busy=VmBusyError),
    ):
        live.update({"call-1", "call-2", "call-3"})
        with pytest.raises(VmBusyError):
            async with cap.slot("call-4", wait=0, busy=VmBusyError):
                pytest.fail("a fourth slot was admitted past max_vms=3")


async def test_holders_with_live_vms_do_not_block_later_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live: set[str] = set()
    _fake_live(monkeypatch, live)
    cap = vmlifecycle.VmCap(2, 0.0)

    async with cap.slot("call-1", wait=0, busy=VmBusyError):
        live.add("call-1")
        async with cap.slot("call-2", wait=0, busy=VmBusyError):
            live.add("call-2")


async def test_full_cap_with_zero_wait_raises_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_live(monkeypatch, {"run-other"})
    cap = vmlifecycle.VmCap(1, 30.0)

    start = time.monotonic()
    with pytest.raises(VmBusyError):
        async with cap.slot("run-a", wait=0, busy=VmBusyError):
            pytest.fail("admitted into a full cap")
    assert time.monotonic() - start < 1


async def test_slot_freed_during_wait_admits_the_waiter(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = {"run-other"}
    _fake_live(monkeypatch, live)
    cap = vmlifecycle.VmCap(1, 5.0)

    async def _free_later() -> None:
        await asyncio.sleep(0.2)
        live.clear()

    freer = asyncio.create_task(_free_later())
    async with cap.slot("call-a", wait=cap.busy_wait, busy=VmBusyError):
        pass
    await freer


async def test_slot_is_dropped_when_the_body_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_live(monkeypatch, set())
    cap = vmlifecycle.VmCap(1, 0.0)

    async def _fail_inside_slot() -> None:
        async with cap.slot("run-a", wait=0, busy=VmBusyError):
            msg = "boom"
            raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="boom"):
        await _fail_inside_slot()
    async with cap.slot("run-b", wait=0, busy=VmBusyError):
        pass


async def test_relaunch_of_an_already_live_name_is_admitted_at_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_live(monkeypatch, {"run-x"})
    cap = vmlifecycle.VmCap(1, 0.0)

    async with cap.slot("run-x", wait=0, busy=VmBusyError):
        pass


async def test_name_held_twice_stays_reserved_until_the_second_holder_exits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _fake_live(monkeypatch, set())
    cap = vmlifecycle.VmCap(2, 0.0)

    first = cap.slot("run-x", wait=0, busy=VmBusyError)
    second = cap.slot("run-x", wait=0, busy=VmBusyError)
    await first.__aenter__()
    await second.__aenter__()
    await first.__aexit__(None, None, None)

    async with cap.slot("run-y", wait=0, busy=VmBusyError):
        with pytest.raises(VmBusyError):
            async with cap.slot("run-z", wait=0, busy=VmBusyError):
                pytest.fail("run-x is still held by the second holder")

    await second.__aexit__(None, None, None)
    async with (
        cap.slot("run-y", wait=0, busy=VmBusyError),
        cap.slot("run-z", wait=0, busy=VmBusyError),
    ):
        pass
