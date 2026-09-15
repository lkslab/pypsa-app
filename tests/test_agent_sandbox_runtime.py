"""Unit tests for MicroVMRuntime.start()/health(), the SDK monkeypatched.

No KVM and no real microVM boot: every microsandbox symbol `agent.sandbox`
calls is replaced with an in-process fake, and the shared host/image helpers
(`snakedispatch.vmhost.check_vm_host`, `snakedispatch.vmimage.prepare_image`)
are monkeypatched directly rather than the lower-level pieces they wrap --
their own behaviour is covered by tests/snakedispatch/test_vmhost.py and
test_vmimage.py. Still skipped entirely (via importorskip) when the `sandbox`
extra isn't installed, since `agent.sandbox` imports microsandbox at module
level.
"""

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("microsandbox")

from microsandbox import MicrosandboxError, PullPolicy

import agent.sandbox as sandbox_module
from agent.runtime import RuntimeUnavailableError
from agent.sandbox import MicroVMRuntime
from agent.settings import AgentSettings
from snakedispatch.control import APP_DIR
from snakedispatch.vmhost import VmHostError
from snakedispatch.vmimage import PreparedImage, VmImageError

_DEFAULT_PREPARED = PreparedImage(
    ref="ghcr.io/example/sandbox:latest",
    pull_policy=PullPolicy.IF_MISSING,
    digest="sha256:deadbeef",
)


class _FakeProbeSandbox:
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


class _FakeSandbox:
    """Stand-in for `microsandbox.Sandbox`, recording every `create` call."""

    def __init__(self, *, fail_exec: bool = False) -> None:
        self.create_calls: list[dict[str, Any]] = []
        self.fail_exec = fail_exec

    async def create(self, name: str, **kwargs: Any) -> _FakeProbeSandbox:
        self.create_calls.append({"name": name, **kwargs})
        return _FakeProbeSandbox(fail_exec=self.fail_exec)


class _FakeImage:
    """Stand-in for `microsandbox.Image`; only `oci()` runs post-`prepare_image`."""

    def oci(self, reference: str, **kwargs: Any) -> str:
        del kwargs
        return f"oci:{reference}"


class _FakeImageHandle:
    def __init__(self, *, manifest_digest: str | None) -> None:
        self.manifest_digest = manifest_digest


def _settings(**overrides: Any) -> AgentSettings:
    values: dict[str, Any] = {
        "exec_runtime": "microvm",
        "sandbox_image": "ghcr.io/example/sandbox:latest",
        "sandbox_cpus": 1,
        "sandbox_memory_mib": 512,
    }
    values.update(overrides)
    return AgentSettings(**values)


def _patch_healthy_start(
    monkeypatch: pytest.MonkeyPatch,
    *,
    fail_exec: bool = False,
    prepared: PreparedImage = _DEFAULT_PREPARED,
) -> _FakeSandbox:
    """Patch `check_vm_host`, `prepare_image` and the SDK so `start()` reaches
    (and, unless `fail_exec`, passes) the boot probe."""
    fake_sandbox = _FakeSandbox(fail_exec=fail_exec)

    async def fake_prepare_image(setting: str, *, loaded_tag: str) -> PreparedImage:
        del setting, loaded_tag
        return prepared

    monkeypatch.setattr(sandbox_module, "check_vm_host", lambda: None)
    monkeypatch.setattr(sandbox_module, "prepare_image", fake_prepare_image)
    monkeypatch.setattr(sandbox_module, "Sandbox", fake_sandbox)
    monkeypatch.setattr(sandbox_module, "Image", _FakeImage())
    return fake_sandbox


async def test_start_raises_kvm_message_when_check_vm_host_reports_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_check_vm_host() -> None:
        msg = "KVM device /dev/kvm is missing or not accessible"
        raise VmHostError(msg)

    monkeypatch.setattr(sandbox_module, "check_vm_host", fake_check_vm_host)
    runtime = MicroVMRuntime(_settings())

    with pytest.raises(RuntimeUnavailableError, match="KVM device /dev/kvm"):
        await runtime.start()


async def test_start_raises_kernel_message_when_check_vm_host_reports_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fake_check_vm_host() -> None:
        msg = "kernel 5.4 is older than 5.6"
        raise VmHostError(msg)

    monkeypatch.setattr(sandbox_module, "check_vm_host", fake_check_vm_host)
    runtime = MicroVMRuntime(_settings())

    with pytest.raises(
        RuntimeUnavailableError, match=r"kernel 5\.4 is older than 5\.6"
    ):
        await runtime.start()


async def test_start_raises_when_prepare_image_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_prepare_image(setting: str, *, loaded_tag: str) -> PreparedImage:
        del loaded_tag
        msg = f"sandbox image {setting} could not be loaded: MicrosandboxError"
        raise VmImageError(msg)

    monkeypatch.setattr(sandbox_module, "check_vm_host", lambda: None)
    monkeypatch.setattr(sandbox_module, "prepare_image", fake_prepare_image)
    runtime = MicroVMRuntime(_settings())

    with pytest.raises(
        RuntimeUnavailableError, match=r"sandbox image .* could not be loaded"
    ):
        await runtime.start()


async def test_start_raises_image_message_when_boot_probe_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_healthy_start(monkeypatch, fail_exec=True)
    runtime = MicroVMRuntime(_settings())

    with pytest.raises(RuntimeUnavailableError, match="could not be loaded or booted"):
        await runtime.start()


async def test_health_after_successful_start_carries_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_healthy_start(monkeypatch)
    runtime = MicroVMRuntime(_settings())

    await runtime.start()

    health = runtime.health()
    assert health.runtime == "microvm"
    assert health.image_digest == "sha256:deadbeef"
    assert health.kvm_available is True


async def test_start_reads_digest_after_probe_when_prepare_image_reports_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A not-yet-local registry ref makes `prepare_image` report
    `digest=None` (see test_vmimage.py); `start()` must read the digest after
    its own boot probe has pulled the image, rather than leave it None."""
    prepared = PreparedImage(
        ref="ghcr.io/example/sandbox:latest",
        pull_policy=PullPolicy.IF_MISSING,
        digest=None,
    )
    _patch_healthy_start(monkeypatch, prepared=prepared)

    async def fake_get(reference: str) -> Any:
        assert reference == "ghcr.io/example/sandbox:latest"
        return _FakeImageHandle(manifest_digest="sha256:afterboot")

    monkeypatch.setattr(sandbox_module.Image, "get", fake_get, raising=False)
    runtime = MicroVMRuntime(_settings())

    await runtime.start()

    assert runtime.image_digest == "sha256:afterboot"


async def test_start_raises_when_late_digest_read_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prepared = PreparedImage(
        ref="ghcr.io/example/sandbox:latest",
        pull_policy=PullPolicy.IF_MISSING,
        digest=None,
    )
    _patch_healthy_start(monkeypatch, prepared=prepared)

    async def fake_get(reference: str) -> Any:
        del reference
        msg = "digest lookup failed"
        raise MicrosandboxError(msg)

    monkeypatch.setattr(sandbox_module.Image, "get", fake_get, raising=False)
    runtime = MicroVMRuntime(_settings())

    with pytest.raises(RuntimeUnavailableError, match="could not be loaded or booted"):
        await runtime.start()


async def test_start_adopts_the_ref_and_pull_policy_prepare_image_returns(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`start()` must carry `prepare_image`'s resolution through unchanged:
    the tarball-vs-registry decision itself is exercised in
    tests/snakedispatch/test_vmimage.py, not here."""
    prepared = PreparedImage(
        ref="pypsa-app-sandbox:loaded",
        pull_policy=PullPolicy.NEVER,
        digest="sha256:cafef00d",
    )
    fake_sandbox = _patch_healthy_start(monkeypatch, prepared=prepared)
    runtime = MicroVMRuntime(_settings(sandbox_image="/some/tarball.tar"))

    await runtime.start()

    assert runtime.image_ref == "pypsa-app-sandbox:loaded"
    assert runtime.pull_policy == PullPolicy.NEVER
    assert runtime.image_digest == "sha256:cafef00d"
    assert fake_sandbox.create_calls[0]["pull_policy"] == PullPolicy.NEVER


# --- mount table --------------------------------------------------------------


def test_volumes_mounts_the_real_git_dir_read_only(tmp_path: Path) -> None:
    cwd = tmp_path / "project"
    (cwd / ".git").mkdir(parents=True)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    volumes = sandbox_module._volumes(cwd, shadow_root, workdir_quota_mib=512)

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


def test_volumes_shadows_a_missing_git_dir_with_an_empty_read_only_scratch(
    tmp_path: Path,
) -> None:
    """No checkout yet (a provisioned project before its workspace clone):
    the guest must not be able to pre-plant a .git for the clone to inherit."""
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    volumes = sandbox_module._volumes(cwd, shadow_root, workdir_quota_mib=512)

    git = volumes[str(cwd / ".git")]
    assert git.bind == str(shadow_root / "git")
    assert git.readonly is True
    assert list((shadow_root / "git").iterdir()) == []
    assert not (cwd / ".git").exists()
