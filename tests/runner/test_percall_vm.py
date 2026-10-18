"""Unit tests for MicroVMRuntime.start()/health(), the SDK monkeypatched.

No KVM and no real microVM boot: every microsandbox symbol `runner.percall.vm`
calls (via `runner.vmlifecycle`, the one module `create_vm`'s `Sandbox.create`
and `boot_probe` live in) is replaced with an in-process fake, and the shared
host/image helpers (`runner.vmhost.check_vm_host`, `runner.vmimage.prepare_image`)
are monkeypatched directly rather than the lower-level pieces they wrap.
Their own behaviour is covered by tests/runner/test_vmhost.py and
test_vmimage.py. Still skipped entirely (via importorskip) when the `microvm`
extra isn't installed, since `runner.percall.vm` imports microsandbox at module
level.
"""

import tempfile
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("microsandbox")

from microsandbox import ExecEventType, MicrosandboxError, PullPolicy

import runner.percall.vm as vm_module
from runner import vmlifecycle
from runner.caching import output_cache_path
from runner.control import APP_DIR
from runner.percall.executor import ExecutorError, WriteRefusedError
from runner.percall.policy import MountPolicy
from runner.percall.runtime import RuntimeUnavailableError
from runner.percall.vm import MicroVMRuntime
from runner.settings import VmSettings
from runner.vmguest import HostPermissions
from runner.vmhost import VmHostError, VmImageError
from runner.vmimage import PreparedImage
from runner.vmlifecycle import VmCap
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


@pytest.fixture(autouse=True)
def _no_live_vms(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake SDKs have no `list_with`, so the cap sees an empty host."""

    async def _none() -> set[str]:
        return set()

    monkeypatch.setattr(vmlifecycle, "live_vm_names", _none)


def _cap() -> VmCap:
    return VmCap(4, 30.0)


def _vm(**overrides: Any) -> VmSettings:
    values: dict[str, Any] = {
        "image": "ghcr.io/example/runner:latest",
        "pixi_dir": f"{CACHE}/pixi",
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
    monkeypatch.setattr(vmlifecycle, "prepare_image", fake_prepare_image)
    monkeypatch.setattr(vmlifecycle, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlifecycle, "Image", fake_image)
    return fake_sandbox


async def test_start_raises_kvm_message_when_check_vm_host_reports_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_check_vm_host() -> None:
        msg = "KVM device /dev/kvm is missing or not accessible"
        raise VmHostError(msg)

    monkeypatch.setattr(vm_module, "check_vm_host", fake_check_vm_host)
    runtime = MicroVMRuntime(_vm(), _cap())

    with pytest.raises(RuntimeUnavailableError, match="KVM device /dev/kvm"):
        await runtime.start()


async def test_start_raises_kernel_message_when_check_vm_host_reports_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_check_vm_host() -> None:
        msg = "kernel 5.4 is older than 5.6"
        raise VmHostError(msg)

    monkeypatch.setattr(vm_module, "check_vm_host", fake_check_vm_host)
    runtime = MicroVMRuntime(_vm(), _cap())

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
    monkeypatch.setattr(vmlifecycle, "prepare_image", fake_prepare_image)
    runtime = MicroVMRuntime(_vm(), _cap())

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
    runtime = MicroVMRuntime(_vm(image=None), _cap())

    with pytest.raises(RuntimeUnavailableError, match="VM_IMAGE is required"):
        await runtime.start()


async def test_start_raises_when_pixi_dir_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(vm_module, "check_vm_host", lambda: None)
    runtime = MicroVMRuntime(_vm(pixi_dir=None), _cap())

    with pytest.raises(RuntimeUnavailableError, match="VM_PIXI_DIR is required"):
        await runtime.start()


async def test_start_checks_pixi_dir_ahead_of_the_image(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A missing VM_PIXI_DIR is reported even when the image is also
    missing, so the operator sees the pixi dir problem without first fixing
    the image setting and re-running to discover the next one."""
    monkeypatch.setattr(vm_module, "check_vm_host", lambda: None)
    runtime = MicroVMRuntime(_vm(image=None, pixi_dir=None), _cap())

    with pytest.raises(RuntimeUnavailableError, match="VM_PIXI_DIR is required"):
        await runtime.start()


async def test_start_raises_image_message_when_boot_probe_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_healthy_start(monkeypatch, fail_exec=True)
    runtime = MicroVMRuntime(_vm(), _cap())

    with pytest.raises(RuntimeUnavailableError, match="could not be booted"):
        await runtime.start()


async def test_health_after_successful_start_carries_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_healthy_start(monkeypatch)
    runtime = MicroVMRuntime(_vm(), _cap())

    await runtime.start()

    health = runtime.health()
    assert health.runtime == "microvm"
    assert health.image_digest == "sha256:deadbeef"
    assert health.kvm_available is True


async def test_start_prepares_the_image(monkeypatch: pytest.MonkeyPatch) -> None:
    """`start()` boot-probes the one shared image."""
    fake_sandbox = _patch_healthy_start(monkeypatch)
    runtime = MicroVMRuntime(_vm(), _cap())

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

    monkeypatch.setattr(vmlifecycle.Image, "get", fake_get, raising=False)
    runtime = MicroVMRuntime(_vm(), _cap())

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

    monkeypatch.setattr(vmlifecycle.Image, "get", fake_get, raising=False)
    runtime = MicroVMRuntime(_vm(), _cap())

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
    runtime = MicroVMRuntime(_vm(image="/some/tarball.tar"), _cap())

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

    volumes = vm_module.tool_volumes(cwd, shadow_root, _vm(workdir_quota_mib=512))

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

    volumes = vm_module.tool_volumes(cwd, shadow_root, _vm())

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

    volumes = vm_module.tool_volumes(cwd, shadow_root, _vm())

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
        cwd,
        shadow_root,
        _vm(workdir_quota_mib=512),
        policy=MountPolicy(readonly_paths=[str(record_a), str(record_b)]),
    )

    # The three base entries (workdir, app dir shadow, .git), the env store
    # and one per path.
    assert len(volumes) == 6
    for record in (record_a, record_b):
        mount = volumes[str(record)]
        assert mount.bind == str(record)
        assert mount.readonly is True
        assert (mount.noexec, mount.nosuid, mount.nodev) == (True, True, True)
        assert mount.host_permissions == HostPermissions.MIRROR


def test_tool_volumes_workdir_readonly_keeps_only_snakemake_writable(
    tmp_path: Path,
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    volumes = vm_module.tool_volumes(
        cwd,
        shadow_root,
        _vm(workdir_quota_mib=512),
        policy=MountPolicy(workdir_readonly=True),
    )

    assert volumes[str(cwd)].readonly is True
    sub = volumes[str(cwd / ".snakemake")]
    assert sub.bind == str(cwd / ".snakemake")
    assert sub.readonly is False
    assert sub.quota_mib == 512
    assert (cwd / ".snakemake").is_dir()
    assert str(cwd / ".pixi") not in volumes
    assert not (cwd / ".pixi").exists()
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
        cwd,
        shadow_root,
        _vm(workdir_quota_mib=512),
        policy=MountPolicy(workdir_readonly=True),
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
    (cwd / ".snakemake").symlink_to(target)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    with pytest.raises(ExecutorError, match=r"\.snakemake.*plain directory"):
        vm_module.tool_volumes(
            cwd,
            shadow_root,
            _vm(workdir_quota_mib=512),
            policy=MountPolicy(workdir_readonly=True),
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
            cwd,
            shadow_root,
            _vm(workdir_quota_mib=512),
            policy=MountPolicy(workdir_readonly=True),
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
            cwd,
            shadow_root,
            _vm(workdir_quota_mib=512),
            policy=MountPolicy(workdir_readonly=True),
        )


def test_tool_volumes_defaults_keep_the_workdir_writable_with_no_sub_binds(
    tmp_path: Path,
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    volumes = vm_module.tool_volumes(cwd, shadow_root, _vm())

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
        _vm(workdir_quota_mib=512),
        policy=MountPolicy(workdir_readonly=True, writable_paths=[str(scratch)]),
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
    vm = _vm(pixi_dir=str(tmp_path / "pixi"))

    volumes = vm_module.dryrun_volumes(
        cwd,
        shadow_root,
        vm,
        policy=MountPolicy(workdir_readonly=True, writable_paths=[str(scratch)]),
    )

    assert volumes[str(cwd)].readonly is True
    assert volumes[str(cwd / ".snakemake")].readonly is False
    assert str(scratch) in volumes


def test_dryrun_volumes_bind_the_env_store_read_only_with_exec(
    tmp_path: Path,
) -> None:
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    vm = _vm(pixi_dir=str(tmp_path / "pixi"))

    volumes = vm_module.dryrun_volumes(cwd, shadow_root, vm)

    envs = volumes[str(tmp_path / "pixi" / "envs")]
    assert envs.bind == str(tmp_path / "pixi" / "envs")
    assert envs.readonly is True
    assert envs.noexec is not True
    assert envs.quota_mib == vm.cache_quota_mib
    assert str(tmp_path / "pixi" / "cache") not in volumes
    # tool_volumes' own three entries plus the env store.
    assert len(volumes) == 4


def test_tool_volumes_bind_the_env_store_read_only_with_exec(tmp_path: Path) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    vm = _vm(pixi_dir=str(tmp_path / "pixi"))

    volumes = vm_module.tool_volumes(cwd, shadow_root, vm)

    envs = volumes[str(tmp_path / "pixi" / "envs")]
    assert envs.readonly is True
    assert envs.noexec is not True
    assert str(tmp_path / "pixi" / "cache") not in volumes


def test_install_volumes_are_exactly_the_pixi_root_read_write(tmp_path: Path) -> None:
    vm = _vm(pixi_dir=str(tmp_path / "pixi"))

    volumes = vm_module.install_volumes(tmp_path / "pixi" / "envs" / "abc", vm)

    assert list(volumes) == [str(tmp_path / "pixi")]
    root = volumes[str(tmp_path / "pixi")]
    assert root.bind == str(tmp_path / "pixi")
    assert root.readonly is not True
    assert root.quota_mib == vm.cache_quota_mib


def test_install_volumes_for_a_legacy_cache_dir_bind_only_that_dir(
    tmp_path: Path,
) -> None:
    legacy = tmp_path / "data" / "pixi-cache"
    vm = _vm(pixi_dir=None, pixi_cache_dir=str(legacy))

    volumes = vm_module.install_volumes(legacy / "envs" / "abc", vm)

    assert list(volumes) == [str(legacy)]
    assert volumes[str(legacy)].readonly is not True


def test_every_job_class_table_binds_host_path_to_itself_with_mirror(
    tmp_path: Path,
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    vm = _vm(
        pixi_dir=str(tmp_path / "pixi"),
        download_cache_dir=str(tmp_path / "downloads"),
        cache_dir=str(tmp_path / "cache"),
    )

    for job in ("tool", "dryrun", "install"):
        volumes = vm_module._job_volumes(cwd, shadow_root, vm, job)
        assert volumes
        for guest_path, mount in volumes.items():
            assert mount.host_permissions == HostPermissions.MIRROR
            if guest_path.endswith(APP_DIR) or guest_path == "/home/appuser/.cache":
                continue  # a scratch shadow and the download cache keep a guest path
            assert mount.bind == guest_path


def test_only_the_install_table_contains_the_package_cache(tmp_path: Path) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    vm = _vm(pixi_dir=str(tmp_path / "pixi"))
    cache = str(tmp_path / "pixi" / "cache")

    for job in ("tool", "dryrun"):
        assert cache not in vm_module._job_volumes(cwd, shadow_root, vm, job)
    # install binds the whole pixi root, which contains the cache.
    assert str(tmp_path / "pixi") in vm_module._job_volumes(
        cwd, shadow_root, vm, "install"
    )


def test_dryrun_volumes_adds_the_download_cache_bind_when_set(tmp_path: Path) -> None:
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    vm = _vm(
        pixi_dir=str(tmp_path / "pixi"),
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
    vm = _vm(pixi_dir=str(tmp_path / "pixi"), cache_dir=str(cache_dir))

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
    # tool_volumes' own three entries plus the env store and output cache.
    assert len(volumes) == 5


def test_dryrun_volumes_every_bind_is_mirror(tmp_path: Path) -> None:
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    vm = _vm(
        pixi_dir=str(tmp_path / "pixi"),
        download_cache_dir=str(tmp_path / "downloads"),
        cache_dir=str(tmp_path / "cache"),
    )

    volumes = vm_module.dryrun_volumes(cwd, shadow_root, vm)

    assert volumes
    for mount in volumes.values():
        assert mount.host_permissions == HostPermissions.MIRROR


def test_dryrun_env_has_no_pixi_cache_dir() -> None:
    env = vm_module.dryrun_env()

    assert env == {
        "HOME": "/home/appuser",
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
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
    runtime = MicroVMRuntime(_vm(), _cap())
    await runtime.start()
    return runtime


async def test_tool_run_boots_the_shared_image_with_no_network(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runtime = await _started_runtime(monkeypatch)
    exec_sdk = _FakeExecutorVmSdk()
    fake_network = _FakeNetwork()
    monkeypatch.setattr(vmlifecycle, "Sandbox", exec_sdk)
    monkeypatch.setattr(vm_module, "Network", fake_network)
    executor = runtime.executor()

    result = await executor.run(["echo", "hi"], tmp_path, timeout=5, output_cap=1024)

    assert result.exit_code == 0
    assert runtime.image is not None
    [call] = exec_sdk.create_calls
    assert call["image"] == f"oci:{runtime.image.ref}"
    assert call["network"] == fake_network.NONE
    assert call["env"] == vm_module.tool_env()
    assert call["labels"] == {vmlifecycle.LABEL_KIND: vmlifecycle.KIND_CALL}


async def test_run_threads_readonly_paths_into_the_vm_volumes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runtime = await _started_runtime(monkeypatch)
    exec_sdk = _FakeExecutorVmSdk()
    fake_network = _FakeNetwork()
    monkeypatch.setattr(vmlifecycle, "Sandbox", exec_sdk)
    monkeypatch.setattr(vm_module, "Network", fake_network)
    executor = runtime.executor()
    record_path = tmp_path / "networks" / "a"

    result = await executor.run(
        ["echo", "hi"],
        tmp_path,
        timeout=5,
        output_cap=1024,
        policy=MountPolicy(readonly_paths=[str(record_path)]),
    )

    assert result.exit_code == 0
    [call] = exec_sdk.create_calls
    mount = call["volumes"][str(record_path)]
    assert mount.bind == str(record_path)
    assert mount.readonly is True
    assert mount.host_permissions == HostPermissions.MIRROR


async def test_dryrun_run_boots_the_shared_image_with_public_network_and_env_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    runtime = await _started_runtime(monkeypatch)
    exec_sdk = _FakeExecutorVmSdk()
    fake_network = _FakeNetwork()
    monkeypatch.setattr(vmlifecycle, "Sandbox", exec_sdk)
    monkeypatch.setattr(vm_module, "Network", fake_network)
    executor = runtime.executor()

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
    assert call["env"] == vm_module.dryrun_env()
    assert "PIXI_CACHE_DIR" not in call["env"]
    layout = runtime.vm.pixi_layout
    assert layout is not None
    volumes = call["volumes"]
    assert volumes[layout.envs_dir].readonly is True
    assert layout.cache_dir not in volumes


async def test_install_run_boots_with_public_network_install_sizing_and_the_pixi_root(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = await _started_runtime(monkeypatch)
    exec_sdk = _FakeExecutorVmSdk()
    fake_network = _FakeNetwork()
    monkeypatch.setattr(vmlifecycle, "Sandbox", exec_sdk)
    monkeypatch.setattr(vm_module, "Network", fake_network)
    layout = runtime.vm.pixi_layout
    assert layout is not None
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
    [call] = exec_sdk.create_calls
    vm = runtime.vm
    assert call["network"] == fake_network.from_profiles(
        vm_module.NetworkProfile.PUBLIC
    )
    assert call["cpus"] == vm.install_cpus
    assert call["memory"] == vm.install_memory_mib
    assert call["env"] == vm_module.guest_env()
    assert list(call["volumes"]) == [layout.root]
    assert call["volumes"][layout.root].readonly is not True


# --- MicroVMExecutor: staged inputs and write_text (mocked SDK; the real
# mount-table guarantees are kvm-marked in test_percall_vm_executor.py) --------


def _patch_exec_sdk(
    monkeypatch: pytest.MonkeyPatch, *, fail_writes: bool = False
) -> _FakeExecutorVmSdk:
    exec_sdk = _FakeExecutorVmSdk(fail_writes=fail_writes)
    monkeypatch.setattr(vmlifecycle, "Sandbox", exec_sdk)
    monkeypatch.setattr(vm_module, "Network", _FakeNetwork())
    return exec_sdk


async def test_run_places_staged_files_in_the_guest_before_the_exec(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A `stage` entry is written through the guest fs ahead of the command,
    and the agent process never writes it to the host."""
    runtime = await _started_runtime(monkeypatch)
    exec_sdk = _patch_exec_sdk(monkeypatch)
    executor = runtime.executor()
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
    executor = runtime.executor()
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
    executor = runtime.executor()

    await executor.run(
        ["true"],
        tmp_path,
        timeout=5,
        output_cap=1024,
        policy=MountPolicy(workdir_readonly=True),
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
    executor = runtime.executor()

    await executor.write_text(
        "a.txt", "x", tmp_path, policy=MountPolicy(workdir_readonly=True)
    )

    [call] = exec_sdk.create_calls
    assert call["volumes"][str(tmp_path)].readonly is True


async def test_run_reports_a_staging_failure_as_a_result_not_a_raise(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The VM booted and only placing the inputs failed, a result the tool
    reports rather than a turn failure."""
    runtime = await _started_runtime(monkeypatch)
    exec_sdk = _patch_exec_sdk(monkeypatch, fail_writes=True)
    executor = runtime.executor()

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
    executor = runtime.executor()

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
    executor = runtime.executor()

    with pytest.raises(WriteRefusedError, match=r"'\.git/config'"):
        await executor.write_text(".git/config", "[core]", tmp_path)

    [vm] = exec_sdk.vms
    assert vm.destroyed
