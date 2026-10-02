"""Unit tests for MicroVMRuntime.start()/health(), the SDK monkeypatched.

No KVM and no real microVM boot: every microsandbox symbol `agent.vm`
calls (via `runner.vmlaunch`, the one module `create_vm`'s `Sandbox.create`
and `boot_probe` live in) is replaced with an in-process fake, and the shared
host/image helpers (`runner.vmhost.check_vm_host`, `runner.vmimage.prepare_image`)
are monkeypatched directly rather than the lower-level pieces they wrap.
Their own behaviour is covered by tests/runner/test_vmhost.py and
test_vmimage.py. Still skipped entirely (via importorskip) when the `microvm`
extra isn't installed, since `agent.vm` imports microsandbox at module
level.
"""

import asyncio
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("microsandbox")

from microsandbox import ExecEventType, MicrosandboxError, PullPolicy

import agent.vm as vm_module
from agent.executor import ExecutorError, WriteRefusedError
from agent.runtime import RuntimeUnavailableError
from agent.settings import AgentSettings
from agent.vm import MicroVMRuntime
from runner import vmlaunch
from runner.caching import output_cache_path
from runner.control import APP_DIR
from runner.settings import VmSettings
from runner.vmguest import HostPermissions
from runner.vmhost import VmHostError
from runner.vmimage import PreparedImage, VmImageError
from tests.helpers.git import mark_checkout

# A real dir, since `vmguest.cache_mount` creates its host path.
CACHE = tempfile.mkdtemp(prefix="vm-cache-")

_DEFAULT_PREPARED = PreparedImage(
    ref="ghcr.io/example/runner:latest",
    pull_policy=PullPolicy.IF_MISSING,
    digest="sha256:deadbeef",
)


class _FakeProbeVm:
    def __init__(self, *, fail_exec: bool = False) -> None:
        self.fail_exec = fail_exec
        self.destroyed = False

    async def exec(self, cmd: str, args: list[str] | None = None) -> None:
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


class _FakeVmSdk:
    """Stand-in for `microsandbox.Sandbox`, recording every `create` call."""

    def __init__(self, *, fail_exec: bool = False) -> None:
        self.create_calls: list[dict[str, Any]] = []
        self.fail_exec = fail_exec

    async def create(self, name: str, **kwargs: Any) -> _FakeProbeVm:
        self.create_calls.append({"name": name, **kwargs})
        return _FakeProbeVm(fail_exec=self.fail_exec)


class _FakeImage:
    """Stand-in for `microsandbox.Image`. Only `oci()` runs post-`prepare_image`."""

    def oci(self, reference: str, **kwargs: Any) -> str:
        del kwargs
        return f"oci:{reference}"


class _FakeImageHandle:
    def __init__(self, *, manifest_digest: str | None) -> None:
        self.manifest_digest = manifest_digest


def _settings(**overrides: Any) -> AgentSettings:
    values: dict[str, Any] = {"exec_runtime": "microvm"}
    values.update(overrides)
    return AgentSettings(**values)


def _vm(**overrides: Any) -> VmSettings:
    values: dict[str, Any] = {
        "image": "ghcr.io/example/runner:latest",
        "pixi_cache_dir": f"{CACHE}/pixi",
        "dryrun_cpus": 1,
        "dryrun_memory_mib": 512,
    }
    values.update(overrides)
    return VmSettings(**values)


def _patch_healthy_start(
    monkeypatch: pytest.MonkeyPatch,
    *,
    fail_exec: bool = False,
    prepared: PreparedImage = _DEFAULT_PREPARED,
) -> _FakeVmSdk:
    """Patch `check_vm_host`, `prepare_image` and the SDK so `start()` reaches
    (and, unless `fail_exec`, passes) the one boot probe."""
    fake_sandbox = _FakeVmSdk(fail_exec=fail_exec)

    async def fake_prepare_image(setting: str, *, loaded_tag: str) -> PreparedImage:
        del setting, loaded_tag
        return prepared

    fake_image = _FakeImage()
    monkeypatch.setattr(vm_module, "check_vm_host", lambda: None)
    monkeypatch.setattr(vmlaunch, "prepare_image", fake_prepare_image)
    monkeypatch.setattr(vmlaunch, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlaunch, "Image", fake_image)
    return fake_sandbox


async def test_start_raises_kvm_message_when_check_vm_host_reports_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_check_vm_host() -> None:
        msg = "KVM device /dev/kvm is missing or not accessible"
        raise VmHostError(msg)

    monkeypatch.setattr(vm_module, "check_vm_host", fake_check_vm_host)
    runtime = MicroVMRuntime(_settings(), _vm())

    with pytest.raises(RuntimeUnavailableError, match="KVM device /dev/kvm"):
        await runtime.start()


async def test_start_raises_kernel_message_when_check_vm_host_reports_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_check_vm_host() -> None:
        msg = "kernel 5.4 is older than 5.6"
        raise VmHostError(msg)

    monkeypatch.setattr(vm_module, "check_vm_host", fake_check_vm_host)
    runtime = MicroVMRuntime(_settings(), _vm())

    with pytest.raises(
        RuntimeUnavailableError, match=r"kernel 5\.4 is older than 5\.6"
    ):
        await runtime.start()


async def test_start_raises_when_prepare_image_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_prepare_image(setting: str, *, loaded_tag: str) -> PreparedImage:
        del loaded_tag
        msg = f"guest image {setting} could not be loaded: MicrosandboxError"
        raise VmImageError(msg)

    monkeypatch.setattr(vm_module, "check_vm_host", lambda: None)
    monkeypatch.setattr(vmlaunch, "prepare_image", fake_prepare_image)
    runtime = MicroVMRuntime(_settings(), _vm())

    with pytest.raises(
        RuntimeUnavailableError, match=r"guest image .* could not be loaded"
    ):
        await runtime.start()


# --- start(): the microvm-requires-X checks (image/cache settings live on
# VmSettings) -----------------------------------------------------------


async def test_start_raises_when_image_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(vm_module, "check_vm_host", lambda: None)
    runtime = MicroVMRuntime(_settings(), _vm(image=None))

    with pytest.raises(RuntimeUnavailableError, match="VM_IMAGE is required"):
        await runtime.start()


async def test_start_raises_when_pixi_cache_dir_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(vm_module, "check_vm_host", lambda: None)
    runtime = MicroVMRuntime(_settings(), _vm(pixi_cache_dir=None))

    with pytest.raises(RuntimeUnavailableError, match="VM_PIXI_CACHE_DIR is required"):
        await runtime.start()


async def test_start_checks_pixi_cache_dir_ahead_of_the_image(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing pixi cache dir is reported even when the image is also
    missing, so the operator sees the cache dir problem without first fixing
    the image setting and re-running to discover the next one."""
    monkeypatch.setattr(vm_module, "check_vm_host", lambda: None)
    runtime = MicroVMRuntime(_settings(), _vm(image=None, pixi_cache_dir=None))

    with pytest.raises(RuntimeUnavailableError, match="VM_PIXI_CACHE_DIR is required"):
        await runtime.start()


async def test_start_raises_image_message_when_boot_probe_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_healthy_start(monkeypatch, fail_exec=True)
    runtime = MicroVMRuntime(_settings(), _vm())

    with pytest.raises(RuntimeUnavailableError, match="could not be booted"):
        await runtime.start()


async def test_health_after_successful_start_carries_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_healthy_start(monkeypatch)
    runtime = MicroVMRuntime(_settings(), _vm())

    await runtime.start()

    health = runtime.health()
    assert health.runtime == "microvm"
    assert health.image_digest == "sha256:deadbeef"
    assert health.kvm_available is True


async def test_start_prepares_the_image(monkeypatch: pytest.MonkeyPatch) -> None:
    """`start()` boot-probes the one shared image."""
    fake_sandbox = _patch_healthy_start(monkeypatch)
    runtime = MicroVMRuntime(_settings(), _vm())

    await runtime.start()

    assert runtime.image is not None
    assert runtime.image.ref == "ghcr.io/example/runner:latest"
    assert runtime.image.digest == "sha256:deadbeef"
    # One boot probe for the one shared image.
    assert len(fake_sandbox.create_calls) == 1


async def test_start_reads_digest_after_probe_when_prepare_image_reports_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A not-yet-local registry ref makes `prepare_image` report
    `digest=None` (see test_vmimage.py). `start()` must read the digest after
    its own boot probe has pulled the image, rather than leave it None."""
    prepared = PreparedImage(
        ref="ghcr.io/example/runner:latest",
        pull_policy=PullPolicy.IF_MISSING,
        digest=None,
    )
    _patch_healthy_start(monkeypatch, prepared=prepared)

    async def fake_get(reference: str) -> Any:
        assert reference == "ghcr.io/example/runner:latest"
        return _FakeImageHandle(manifest_digest="sha256:afterboot")

    monkeypatch.setattr(vmlaunch.Image, "get", fake_get, raising=False)
    runtime = MicroVMRuntime(_settings(), _vm())

    await runtime.start()

    assert runtime.image_digest == "sha256:afterboot"


async def test_start_raises_when_late_digest_read_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepared = PreparedImage(
        ref="ghcr.io/example/runner:latest",
        pull_policy=PullPolicy.IF_MISSING,
        digest=None,
    )
    _patch_healthy_start(monkeypatch, prepared=prepared)

    async def fake_get(reference: str) -> Any:
        del reference
        msg = "digest lookup failed"
        raise MicrosandboxError(msg)

    monkeypatch.setattr(vmlaunch.Image, "get", fake_get, raising=False)
    runtime = MicroVMRuntime(_settings(), _vm())

    with pytest.raises(RuntimeUnavailableError, match="could not be booted"):
        await runtime.start()


async def test_start_adopts_the_ref_and_pull_policy_prepare_image_returns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`start()` must carry `prepare_image`'s resolution through unchanged.
    The tarball-vs-registry decision itself is exercised in
    tests/runner/test_vmimage.py, not here."""
    prepared = PreparedImage(
        ref="pypsa-app-vm:loaded",
        pull_policy=PullPolicy.NEVER,
        digest="sha256:cafef00d",
    )
    fake_sandbox = _patch_healthy_start(monkeypatch, prepared=prepared)
    runtime = MicroVMRuntime(_settings(), _vm(image="/some/tarball.tar"))

    await runtime.start()

    assert runtime.image is not None
    assert runtime.image.ref == "pypsa-app-vm:loaded"
    assert runtime.image.pull_policy == PullPolicy.NEVER
    assert runtime.image_digest == "sha256:cafef00d"
    assert fake_sandbox.create_calls[0]["pull_policy"] == PullPolicy.NEVER


# --- mount table --------------------------------------------------------------


def test_tool_volumes_mounts_the_real_git_dir_read_only(tmp_path: Path) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    volumes = vm_module.tool_volumes(cwd, shadow_root, workdir_quota_mib=512)

    workdir = volumes[str(cwd)]
    assert workdir.bind == str(cwd)
    assert workdir.readonly is False
    assert workdir.quota_mib == 512

    app_dir = volumes[str(cwd / APP_DIR)]
    assert app_dir.bind == str(shadow_root / "app_dir")
    assert (shadow_root / "app_dir").is_dir()
    assert app_dir.readonly is False

    git = volumes[str(cwd / ".git")]
    assert git.bind == str(cwd / ".git")
    assert git.readonly is True
    assert (git.noexec, git.nosuid, git.nodev) == (True, True, True)


def test_tool_volumes_shadows_a_missing_git_dir_with_an_empty_read_only_scratch(
    tmp_path: Path,
) -> None:
    """No checkout yet (a provisioned project before its workflow clone).
    The guest must not be able to pre-plant a .git for the clone to inherit."""
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    volumes = vm_module.tool_volumes(cwd, shadow_root, workdir_quota_mib=512)

    git = volumes[str(cwd / ".git")]
    assert git.bind == str(shadow_root / "git")
    assert git.readonly is True
    assert list((shadow_root / "git").iterdir()) == []
    assert not (cwd / ".git").exists()


def test_tool_volumes_every_bind_is_mirror(tmp_path: Path) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    volumes = vm_module.tool_volumes(cwd, shadow_root, workdir_quota_mib=512)

    assert volumes
    for mount in volumes.values():
        assert mount.host_permissions == HostPermissions.MIRROR


def test_tool_volumes_adds_one_readonly_noexec_bind_per_record_path(
    tmp_path: Path,
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    record_a = tmp_path / "networks" / "a"
    record_b = tmp_path / "networks" / "b"

    volumes = vm_module.tool_volumes(
        cwd, shadow_root, workdir_quota_mib=512, readonly_paths=[record_a, record_b]
    )

    # The three base entries (workdir, app dir shadow, .git) plus one per path.
    assert len(volumes) == 5
    for record in (record_a, record_b):
        mount = volumes[str(record)]
        assert mount.bind == str(record)
        assert mount.readonly is True
        assert (mount.noexec, mount.nosuid, mount.nodev) == (True, True, True)
        assert mount.host_permissions == HostPermissions.MIRROR


def test_tool_volumes_workdir_readonly_keeps_pixi_and_snakemake_writable(
    tmp_path: Path,
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    volumes = vm_module.tool_volumes(
        cwd, shadow_root, workdir_quota_mib=512, workdir_readonly=True
    )

    assert volumes[str(cwd)].readonly is True
    for name in (".pixi", ".snakemake"):
        sub = volumes[str(cwd / name)]
        assert sub.bind == str(cwd / name)
        assert sub.readonly is False
        assert sub.quota_mib == 512
        assert (cwd / name).is_dir()
    assert volumes[str(cwd / ".git")].readonly is True
    assert volumes[str(cwd / APP_DIR)].readonly is False


def test_tool_volumes_workdir_readonly_creates_the_shadowed_mountpoints(
    tmp_path: Path,
) -> None:
    """A read-only share leaves the guest unable to create the `.pypsa-app`
    and `.git` mountpoints, so a workdir missing them must get them
    host-side or the VM fails to boot."""
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    volumes = vm_module.tool_volumes(
        cwd, shadow_root, workdir_quota_mib=512, workdir_readonly=True
    )

    assert (cwd / APP_DIR).is_dir()
    assert (cwd / ".git").is_dir()
    assert volumes[str(cwd / ".git")].bind == str(shadow_root / "git")


def test_tool_volumes_workdir_readonly_refuses_a_symlinked_sub_dir(
    tmp_path: Path,
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    target = tmp_path / "elsewhere"
    target.mkdir()
    (cwd / ".pixi").symlink_to(target)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    with pytest.raises(ExecutorError, match=r"\.pixi.*plain directory"):
        vm_module.tool_volumes(
            cwd, shadow_root, workdir_quota_mib=512, workdir_readonly=True
        )


def test_tool_volumes_workdir_readonly_refuses_a_dangling_symlink_sub_dir(
    tmp_path: Path,
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    (cwd / ".snakemake").symlink_to(tmp_path / "missing")
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    with pytest.raises(ExecutorError, match="plain directory"):
        vm_module.tool_volumes(
            cwd, shadow_root, workdir_quota_mib=512, workdir_readonly=True
        )


def test_tool_volumes_workdir_readonly_refuses_a_regular_file_sub_dir(
    tmp_path: Path,
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    (cwd / ".snakemake").write_text("x")
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    with pytest.raises(ExecutorError, match=r"\.snakemake.*plain directory"):
        vm_module.tool_volumes(
            cwd, shadow_root, workdir_quota_mib=512, workdir_readonly=True
        )


def test_tool_volumes_defaults_keep_the_workdir_writable_with_no_sub_binds(
    tmp_path: Path,
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    volumes = vm_module.tool_volumes(cwd, shadow_root, workdir_quota_mib=512)

    assert volumes[str(cwd)].readonly is False
    assert str(cwd / ".pixi") not in volumes
    assert str(cwd / ".snakemake") not in volumes
    assert not (cwd / ".snakemake").exists()


def test_tool_volumes_writable_paths_add_read_write_binds(tmp_path: Path) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    scratch = tmp_path / "scratch"

    volumes = vm_module.tool_volumes(
        cwd,
        shadow_root,
        workdir_quota_mib=512,
        workdir_readonly=True,
        writable_paths=[scratch],
    )

    mount = volumes[str(scratch)]
    assert mount.bind == str(scratch)
    assert mount.readonly is False
    assert mount.host_permissions == HostPermissions.MIRROR


def test_dryrun_volumes_carry_the_workdir_readonly_flags(tmp_path: Path) -> None:
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    scratch = tmp_path / "scratch"
    vm = _vm(pixi_cache_dir=str(tmp_path / "pixi-cache"))

    volumes = vm_module.dryrun_volumes(
        cwd, shadow_root, vm, workdir_readonly=True, writable_paths=[scratch]
    )

    assert volumes[str(cwd)].readonly is True
    assert volumes[str(cwd / ".snakemake")].readonly is False
    assert volumes[str(cwd / ".pixi")].readonly is False
    assert str(scratch) in volumes


def test_dryrun_volumes_adds_the_pixi_cache_bind(tmp_path: Path) -> None:
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    vm = _vm(pixi_cache_dir=str(tmp_path / "pixi-cache"))

    volumes = vm_module.dryrun_volumes(cwd, shadow_root, vm)

    pixi_mount = volumes[str(tmp_path / "pixi-cache")]
    assert pixi_mount.bind == str(tmp_path / "pixi-cache")
    assert pixi_mount.quota_mib == vm.cache_quota_mib
    assert pixi_mount.host_permissions == HostPermissions.MIRROR
    # tool_volumes' own three entries plus the pixi cache.
    assert len(volumes) == 4


def test_dryrun_volumes_adds_the_download_cache_bind_when_set(tmp_path: Path) -> None:
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    vm = _vm(
        pixi_cache_dir=str(tmp_path / "pixi-cache"),
        download_cache_dir=str(tmp_path / "downloads"),
    )

    volumes = vm_module.dryrun_volumes(cwd, shadow_root, vm)

    download_mount = volumes["/home/appuser/.cache"]
    assert download_mount.bind == str(tmp_path / "downloads")
    assert download_mount.quota_mib == vm.cache_quota_mib
    assert download_mount.host_permissions == HostPermissions.MIRROR
    assert len(volumes) == 5


def test_dryrun_volumes_adds_the_output_cache_bind_read_only_when_set(
    tmp_path: Path,
) -> None:
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    cache_dir = tmp_path / "cache"
    vm = _vm(pixi_cache_dir=str(tmp_path / "pixi-cache"), cache_dir=str(cache_dir))

    volumes = vm_module.dryrun_volumes(cwd, shadow_root, vm)

    output_cache = Path(output_cache_path(str(cache_dir)))
    output_mount = volumes[str(output_cache)]
    assert output_mount.bind == str(output_cache)
    assert output_mount.readonly is True
    assert output_mount.quota_mib == vm.cache_quota_mib
    assert output_mount.host_permissions == HostPermissions.MIRROR
    # The bind target is created if missing, so a project that never populated
    # the cache still starts its dry-run VM.
    assert output_cache.is_dir()
    # tool_volumes' own three entries plus the pixi and output caches.
    assert len(volumes) == 5


def test_dryrun_volumes_every_bind_is_mirror(tmp_path: Path) -> None:
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    vm = _vm(
        pixi_cache_dir=str(tmp_path / "pixi-cache"),
        download_cache_dir=str(tmp_path / "downloads"),
        cache_dir=str(tmp_path / "cache"),
    )

    volumes = vm_module.dryrun_volumes(cwd, shadow_root, vm)

    assert volumes
    for mount in volumes.values():
        assert mount.host_permissions == HostPermissions.MIRROR


def test_dryrun_env_carries_the_pixi_cache_dir() -> None:
    vm = _vm(pixi_cache_dir=f"{CACHE}/pixi")

    env = vm_module.dryrun_env(vm)

    assert env == {
        "HOME": "/home/appuser",
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "PIXI_CACHE_DIR": f"{CACHE}/pixi",
        "PYTHONUNBUFFERED": "1",
    }


# --- MicroVMExecutor.run: job-class dispatch -----------------------------------


class _FakeExecEvent:
    def __init__(
        self,
        event_type: ExecEventType,
        data: bytes | None = None,
        code: int | None = None,
    ) -> None:
        self.event_type = event_type
        self.data = data
        self.code = code


class _FakeExecHandle:
    """A canned, immediately-successful `ExecHandle`, counting `kill` calls so
    tests can assert whether (and how often) a cleanup path reached for it."""

    def __init__(self, events: list[_FakeExecEvent]) -> None:
        self._events = events
        self.kill_calls = 0

    def __aiter__(self):
        return self._iter()

    async def _iter(self):
        for event in self._events:
            yield event

    async def kill(self) -> None:
        self.kill_calls += 1


class _FakeGuestFs:
    """Stand-in for `Sandbox.fs`, journaling into the owning VM's `log`."""

    def __init__(self, vm: "_FakeRunVm", *, fail_writes: bool) -> None:
        self._vm = vm
        self._fail_writes = fail_writes

    async def write(self, path: str, data: bytes) -> None:
        if self._fail_writes:
            msg = "Read-only file system"
            raise MicrosandboxError(msg)
        self._vm.log.append(f"write:{path}:{data.decode()}")

    async def mkdir(self, path: str) -> None:
        self._vm.log.append(f"mkdir:{path}")


class _FakeRunVm:
    """Stand-in for the object `Sandbox.create(...)` returns to the executor."""

    def __init__(self, *, fail_writes: bool = False) -> None:
        self.destroyed = False
        self.log: list[str] = []
        self.fs = _FakeGuestFs(self, fail_writes=fail_writes)

    async def exec_stream(self, *args: Any, **kwargs: Any) -> _FakeExecHandle:
        del args, kwargs
        self.log.append("exec")
        return _FakeExecHandle(
            [
                _FakeExecEvent(ExecEventType.STDOUT, data=b"ok"),
                _FakeExecEvent(ExecEventType.EXITED, code=0),
            ]
        )

    async def destroy(self, *, force: bool = False) -> None:
        del force
        self.destroyed = True


class _FakeExecutorVmSdk:
    """Stand-in for `microsandbox.Sandbox` as `MicroVMExecutor` calls it.
    Records every `create` call and hands back a canned successful exec."""

    def __init__(self, *, fail_writes: bool = False) -> None:
        self.create_calls: list[dict[str, Any]] = []
        self.vms: list[_FakeRunVm] = []
        self._fail_writes = fail_writes

    async def create(self, name: str, **kwargs: Any) -> _FakeRunVm:
        self.create_calls.append({"name": name, **kwargs})
        vm = _FakeRunVm(fail_writes=self._fail_writes)
        self.vms.append(vm)
        return vm


class _FakeNetwork:
    """Stand-in for `microsandbox.Network`. Returns identifiable sentinels
    instead of relying on the real SDK's `Network` supporting equality."""

    NONE = "network:none"

    def none(self) -> str:
        return self.NONE

    def from_profiles(self, *profiles: Any) -> tuple[str, ...]:
        return ("network:profiles", *(str(p) for p in profiles))


async def _started_runtime(monkeypatch: pytest.MonkeyPatch) -> MicroVMRuntime:
    _patch_healthy_start(monkeypatch)
    runtime = MicroVMRuntime(_settings(), _vm())
    await runtime.start()
    return runtime


async def test_tool_run_boots_the_shared_image_with_no_network(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runtime = await _started_runtime(monkeypatch)
    exec_sdk = _FakeExecutorVmSdk()
    fake_network = _FakeNetwork()
    monkeypatch.setattr(vmlaunch, "Sandbox", exec_sdk)
    monkeypatch.setattr(vm_module, "Network", fake_network)
    executor = runtime.executor_for("user-1")

    result = await executor.run(["echo", "hi"], tmp_path, timeout=5, output_cap=1024)

    assert result.exit_code == 0
    assert runtime.image is not None
    [call] = exec_sdk.create_calls
    assert call["image"] == f"oci:{runtime.image.ref}"
    assert call["network"] == fake_network.NONE
    assert call["env"] == vm_module.tool_env()


async def test_run_threads_readonly_paths_into_the_vm_volumes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runtime = await _started_runtime(monkeypatch)
    exec_sdk = _FakeExecutorVmSdk()
    fake_network = _FakeNetwork()
    monkeypatch.setattr(vmlaunch, "Sandbox", exec_sdk)
    monkeypatch.setattr(vm_module, "Network", fake_network)
    executor = runtime.executor_for("user-1")
    record_path = tmp_path / "networks" / "a"

    result = await executor.run(
        ["echo", "hi"],
        tmp_path,
        timeout=5,
        output_cap=1024,
        readonly_paths=[record_path],
    )

    assert result.exit_code == 0
    [call] = exec_sdk.create_calls
    mount = call["volumes"][str(record_path)]
    assert mount.bind == str(record_path)
    assert mount.readonly is True
    assert mount.host_permissions == HostPermissions.MIRROR


async def test_dryrun_run_boots_the_shared_image_with_public_network_and_pixi_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runtime = await _started_runtime(monkeypatch)
    exec_sdk = _FakeExecutorVmSdk()
    fake_network = _FakeNetwork()
    monkeypatch.setattr(vmlaunch, "Sandbox", exec_sdk)
    monkeypatch.setattr(vm_module, "Network", fake_network)
    executor = runtime.executor_for("user-1")

    result = await executor.run(
        ["pixi", "run", "snakemake", "-n"],
        tmp_path,
        timeout=5,
        output_cap=1024,
        job="dryrun",
    )

    assert result.exit_code == 0
    [call] = exec_sdk.create_calls
    assert runtime.image is not None
    assert call["image"] == f"oci:{runtime.image.ref}"
    expected_network = fake_network.from_profiles(vm_module.NetworkProfile.PUBLIC)
    assert call["network"] == expected_network
    assert call["env"] == vm_module.dryrun_env(runtime.vm)
    pixi_cache_dir = runtime.vm.pixi_cache_dir
    assert pixi_cache_dir is not None
    volumes = call["volumes"]
    mirror = HostPermissions.MIRROR
    assert volumes[pixi_cache_dir].bind == pixi_cache_dir
    assert volumes[pixi_cache_dir].host_permissions == mirror


# --- MicroVMExecutor: staged inputs and write_text (mocked SDK; the real
# mount-table guarantees are kvm-marked in test_agent_vm_executor.py) --------


def _patch_exec_sdk(
    monkeypatch: pytest.MonkeyPatch, *, fail_writes: bool = False
) -> _FakeExecutorVmSdk:
    exec_sdk = _FakeExecutorVmSdk(fail_writes=fail_writes)
    monkeypatch.setattr(vmlaunch, "Sandbox", exec_sdk)
    monkeypatch.setattr(vm_module, "Network", _FakeNetwork())
    return exec_sdk


async def test_run_places_staged_files_in_the_guest_before_the_exec(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A `stage` entry is written through the guest fs ahead of the command,
    and the agent process never writes it to the host."""
    runtime = await _started_runtime(monkeypatch)
    exec_sdk = _patch_exec_sdk(monkeypatch)
    executor = runtime.executor_for("user-1")
    rel = ".pypsa-app/.stage-abc.py"

    result = await executor.run(
        ["python3", rel],
        tmp_path,
        timeout=5,
        output_cap=1024,
        stage={rel: "print(1)"},
    )

    assert result.exit_code == 0
    [vm] = exec_sdk.vms
    assert vm.log[-2:] == [f"write:{tmp_path / rel}:print(1)", "exec"]
    assert not (tmp_path / ".pypsa-app").exists()
    assert vm.destroyed


async def test_stream_places_staged_files_in_the_guest_before_the_exec(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runtime = await _started_runtime(monkeypatch)
    exec_sdk = _patch_exec_sdk(monkeypatch)
    executor = runtime.executor_for("user-1")
    rel = ".pypsa-app/.stage-abc.json"

    items = [
        item
        async for item in executor.stream(
            ["cat", rel],
            tmp_path,
            timeout=5,
            output_cap=1024,
            stage={rel: "{}"},
        )
    ]

    assert isinstance(items[-1], vm_module.ExecResult)
    assert items[-1].exit_code == 0
    [vm] = exec_sdk.vms
    assert vm.log[-2:] == [f"write:{tmp_path / rel}:{{}}", "exec"]
    assert not (tmp_path / ".pypsa-app").exists()
    assert vm.destroyed


async def test_run_workdir_readonly_records_a_read_only_workdir_volume(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runtime = await _started_runtime(monkeypatch)
    exec_sdk = _patch_exec_sdk(monkeypatch)
    executor = runtime.executor_for("user-1")

    await executor.run(
        ["true"], tmp_path, timeout=5, output_cap=1024, workdir_readonly=True
    )
    await executor.run(["true"], tmp_path, timeout=5, output_cap=1024)

    ro, rw = exec_sdk.create_calls
    assert ro["volumes"][str(tmp_path)].readonly is True
    assert rw["volumes"][str(tmp_path)].readonly is False


async def test_write_text_threads_workdir_readonly_into_the_mount_table(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runtime = await _started_runtime(monkeypatch)
    exec_sdk = _patch_exec_sdk(monkeypatch)
    executor = runtime.executor_for("user-1")

    await executor.write_text("a.txt", "x", tmp_path, workdir_readonly=True)

    [call] = exec_sdk.create_calls
    assert call["volumes"][str(tmp_path)].readonly is True


async def test_run_reports_a_staging_failure_as_a_result_not_a_raise(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The VM booted and only placing the inputs failed, a result the tool
    reports rather than a turn failure."""
    runtime = await _started_runtime(monkeypatch)
    exec_sdk = _patch_exec_sdk(monkeypatch, fail_writes=True)
    executor = runtime.executor_for("user-1")

    result = await executor.run(
        ["python3", "x.py"],
        tmp_path,
        timeout=5,
        output_cap=1024,
        stage={".pypsa-app/.stage-x.py": "print(1)"},
    )

    assert result.exit_code == -1
    assert "staged" in result.stderr
    [vm] = exec_sdk.vms
    assert "exec" not in vm.log
    assert vm.destroyed


async def test_write_text_writes_through_the_guest_fs_with_the_tool_mount_table(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runtime = await _started_runtime(monkeypatch)
    exec_sdk = _patch_exec_sdk(monkeypatch)
    executor = runtime.executor_for("user-1")

    await executor.write_text("results/notes/a.txt", "hello", tmp_path)

    [call] = exec_sdk.create_calls
    volumes = call["volumes"]
    assert str(tmp_path) in volumes
    assert str(tmp_path / APP_DIR) in volumes
    assert call["network"] == _FakeNetwork.NONE
    [vm] = exec_sdk.vms
    assert vm.log[-1] == f"write:{tmp_path / 'results/notes/a.txt'}:hello"
    assert f"mkdir:{tmp_path / 'results'}" in vm.log
    assert f"mkdir:{tmp_path / 'results/notes'}" in vm.log
    # the guest write lands on the host through the bind in a real VM; the
    # fake records it instead, so nothing appears here
    assert not (tmp_path / "results").exists()
    assert vm.destroyed


async def test_write_text_refused_by_the_vm_raises_naming_the_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runtime = await _started_runtime(monkeypatch)
    exec_sdk = _patch_exec_sdk(monkeypatch, fail_writes=True)
    executor = runtime.executor_for("user-1")

    with pytest.raises(WriteRefusedError, match=r"'\.git/config'"):
        await executor.write_text(".git/config", "[core]", tmp_path)

    [vm] = exec_sdk.vms
    assert vm.destroyed


# The tests below drive the event pump and the deadline-expiry drain
# directly, with a fake decoded-line iterator standing in for
# `agent.vm._stream_events` - no VM, no handle iteration.
# They cover the pieces of `MicroVMExecutor.stream`'s byte-counter-capped
# plumbing that don't need a real exec to exercise: everything else in that
# path is `kvm`-marked in test_agent_vm_executor.py.


async def test_exited_flag_survives_a_large_unconsumed_backlog() -> None:
    """EXITED read while a large backlog sits unconsumed in the queue must
    still yield `timed_out=False` at the deadline: `exited` is set the
    instant `_stream_events` reads the terminal event, ahead of anything
    being queued or consumed, so the deadline-expiry drain must trust the
    flag rather than concluding "still running" from an empty `get_nowait`
    or from however much of the backlog it hasn't drained yet."""
    outcome = vm_module._StreamOutcome()
    line_count = 300

    async def fake_events() -> AsyncIterator[str]:
        for i in range(line_count):
            yield f"line-{i}"
        outcome.exited = True
        outcome.exit_code = 0

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    handle = _FakeExecHandle([])
    pump = asyncio.create_task(
        vm_module._pump_events(fake_events(), queue, outcome, handle, "sbx-test")
    )
    # Unbounded queue, put_nowait throughout: the pump runs to completion on
    # its own, nobody needs to drain it for it to make progress.
    await pump
    assert queue.qsize() == line_count + 1  # every line plus the sentinel
    assert outcome.exited
    assert not outcome.truncated  # well under _STREAM_BACKLOG_CAP

    items = [
        item
        async for item in vm_module._drain_events_after_deadline(
            queue, handle, outcome, "sbx-test"
        )
    ]

    assert len(items) == line_count
    assert not outcome.timed_out
    assert outcome.exit_code == 0
    assert handle.kill_calls == 0


async def test_pump_exception_surfaces_to_the_stream_consumer() -> None:
    """A non-timeout exception out of the event iteration must reach the
    caller of `_stream_events_bounded`, not vanish with the pump task or
    leave the consumer hanging until its own deadline."""
    outcome = vm_module._StreamOutcome()

    async def fake_events() -> AsyncIterator[str]:
        yield "a"
        msg = "transport blew up"
        raise RuntimeError(msg)

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    handle = _FakeExecHandle([])
    pump = asyncio.create_task(
        vm_module._pump_events(fake_events(), queue, outcome, handle, "sbx-test")
    )
    items: list[str] = []

    async def _drain() -> None:
        async for item in vm_module._stream_events_bounded(
            queue, handle, outcome, timeout=5, vm_name="sbx-test"
        ):
            items.append(item)  # noqa: PERF401 the partial result before the raise is the point

    with pytest.raises(RuntimeError, match="transport blew up"):
        await _drain()

    assert items == ["a"]
    assert outcome.pump_error is not None
    await pump


async def test_cancel_pump_completes_promptly_against_a_slow_consumer() -> None:
    """Cancelling the pump while it's still producing, with nobody draining
    the queue at all - the slowest possible consumer - must complete
    promptly instead of deadlocking.

    A bounded queue could leave the pump blocked on `put` when cancelled,
    and its `finally: await queue.put(None)` would then block forever
    behind the same full queue, so `_cancel_pump`'s `await pump` would
    never return and the `guest.destroy` right after it in the caller's
    `finally` would never run, leaking the VM. The unbounded queue and
    `put_nowait` throughout make that structurally impossible.
    """
    outcome = vm_module._StreamOutcome()

    async def endless_events() -> AsyncIterator[str]:
        i = 0
        while True:
            yield f"line-{i}"
            i += 1
            await asyncio.sleep(0)

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    handle = _FakeExecHandle([])
    pump = asyncio.create_task(
        vm_module._pump_events(endless_events(), queue, outcome, handle, "sbx-test")
    )
    # Let the pump get well ahead of the (nonexistent) consumer before
    # cancelling it, so it's genuinely mid-production rather than not yet
    # started.
    for _ in range(50):
        await asyncio.sleep(0)

    await asyncio.wait_for(vm_module._cancel_pump(pump), timeout=1)

    assert pump.done()
    # The finally's sentinel put still landed despite nobody draining -
    # the destroy path right after _cancel_pump in the caller is reachable.
    assert queue.qsize() >= 1


async def test_pump_kills_and_truncates_past_the_backlog_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A producer that outruns a slow consumer past `_STREAM_BACKLOG_CAP`
    must be killed by the pump itself and stop, instead of buffering
    unboundedly; the consumer sees the same terminal shape a genuinely
    oversized single line produces: `truncated=True`."""
    monkeypatch.setattr(vm_module, "_STREAM_BACKLOG_CAP", 10)
    outcome = vm_module._StreamOutcome()

    async def fake_events() -> AsyncIterator[str]:
        for _ in range(1000):
            yield "x" * 5

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    handle = _FakeExecHandle([])
    pump = asyncio.create_task(
        vm_module._pump_events(fake_events(), queue, outcome, handle, "sbx-test")
    )
    await pump

    assert outcome.truncated
    assert outcome.killed
    assert handle.kill_calls == 1
    # the pump stopped well short of producing every line
    assert queue.qsize() < 1000

    items = [
        item
        async for item in vm_module._stream_events_bounded(
            queue, handle, outcome, timeout=5, vm_name="sbx-test"
        )
    ]

    assert items  # some lines got through before the cap tripped
    assert outcome.truncated


async def test_pump_kills_and_truncates_on_a_stream_of_empty_lines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A bare `len(line)` charge is 0 for an empty line, so a `\\n`-looping
    exec (e.g. `yes ""`) would never trip `_STREAM_BACKLOG_CAP` and the pump
    would buffer it forever; `_QUEUE_ITEM_OVERHEAD` must charge something per
    item regardless of its length, so this still gets killed and truncated
    the same way a byte-heavy backlog does."""
    monkeypatch.setattr(vm_module, "_STREAM_BACKLOG_CAP", 100)
    outcome = vm_module._StreamOutcome()

    async def fake_events() -> AsyncIterator[str]:
        for _ in range(1000):
            yield ""

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    handle = _FakeExecHandle([])
    pump = asyncio.create_task(
        vm_module._pump_events(fake_events(), queue, outcome, handle, "sbx-test")
    )
    await pump

    assert outcome.truncated
    assert outcome.killed
    assert handle.kill_calls == 1
    # the pump stopped well short of producing every line
    assert queue.qsize() < 1000


async def test_pump_never_kills_on_a_normal_finish() -> None:
    """A stream that finishes normally - EXITED read well under the backlog
    cap - must never reach for `kill`: only a timeout or a truncation does."""
    outcome = vm_module._StreamOutcome()

    async def fake_events() -> AsyncIterator[str]:
        yield "a"
        yield "b"
        outcome.exited = True
        outcome.exit_code = 0

    queue: asyncio.Queue[str | None] = asyncio.Queue()
    handle = _FakeExecHandle([])
    pump = asyncio.create_task(
        vm_module._pump_events(fake_events(), queue, outcome, handle, "sbx-test")
    )

    items = [
        item
        async for item in vm_module._stream_events_bounded(
            queue, handle, outcome, timeout=5, vm_name="sbx-test"
        )
    ]

    await pump
    assert items == ["a", "b"]
    assert not outcome.truncated
    assert not outcome.timed_out
    assert handle.kill_calls == 0
