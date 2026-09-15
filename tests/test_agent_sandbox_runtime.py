"""Unit tests for MicroVMRuntime.start()/health(), the SDK monkeypatched.

No KVM and no real microVM boot: every microsandbox symbol `agent.sandbox`
calls is replaced with an in-process fake, so these run in the plain unit
suite. Still skipped entirely (via importorskip) when the `sandbox` extra
isn't installed, since `agent.sandbox` imports microsandbox at module level.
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


class _FakeImageHandle:
    def __init__(self, manifest_digest: str | None) -> None:
        self.manifest_digest = manifest_digest


class _FakeSandbox:
    """Stand-in for `microsandbox.Sandbox`, recording every `create` call."""

    def __init__(self, *, fail_exec: bool = False) -> None:
        self.create_calls: list[dict[str, Any]] = []
        self.fail_exec = fail_exec

    async def create(self, name: str, **kwargs: Any) -> _FakeProbeSandbox:
        self.create_calls.append({"name": name, **kwargs})
        return _FakeProbeSandbox(fail_exec=self.fail_exec)


class _FakeImage:
    """Stand-in for `microsandbox.Image`."""

    def __init__(
        self, *, digest: str | None = "sha256:deadbeef", fail_get: bool = False
    ) -> None:
        self.load_calls: list[dict[str, Any]] = []
        self.digest = digest
        self.fail_get = fail_get

    def oci(self, reference: str, **kwargs: Any) -> str:
        del kwargs
        return f"oci:{reference}"

    async def load(self, input_path: str, *, tag: str | None = None) -> list[Any]:
        self.load_calls.append({"input_path": input_path, "tag": tag})
        return [_FakeImageHandle(manifest_digest=self.digest)]

    async def get(self, reference: str) -> _FakeImageHandle:
        del reference
        if self.fail_get:
            msg = "digest lookup failed"
            raise MicrosandboxError(msg)
        return _FakeImageHandle(manifest_digest=self.digest)


def _settings(**overrides: Any) -> AgentSettings:
    values: dict[str, Any] = {
        "exec_runtime": "microvm",
        "sandbox_image": "ghcr.io/example/sandbox:latest",
        "sandbox_cpus": 1,
        "sandbox_memory_mib": 512,
    }
    values.update(overrides)
    return AgentSettings(**values)


def _patch_healthy_sdk(
    monkeypatch: pytest.MonkeyPatch, *, fail_exec: bool = False, fail_get: bool = False
) -> tuple[_FakeSandbox, _FakeImage]:
    fake_sandbox = _FakeSandbox(fail_exec=fail_exec)
    fake_image = _FakeImage(fail_get=fail_get)
    monkeypatch.setattr(sandbox_module, "kvm_available", lambda: True)
    monkeypatch.setattr(sandbox_module, "kernel_version", lambda: (5, 10))
    monkeypatch.setattr(sandbox_module, "Sandbox", fake_sandbox)
    monkeypatch.setattr(sandbox_module, "Image", fake_image)
    return fake_sandbox, fake_image


async def test_start_raises_kvm_message_when_kvm_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sandbox_module, "kvm_available", lambda: False)
    runtime = MicroVMRuntime(_settings())

    with pytest.raises(RuntimeUnavailableError, match="KVM device /dev/kvm"):
        await runtime.start()


async def test_start_raises_kernel_message_when_kernel_too_old(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sandbox_module, "kvm_available", lambda: True)
    monkeypatch.setattr(sandbox_module, "kernel_version", lambda: (5, 4))
    runtime = MicroVMRuntime(_settings())

    with pytest.raises(
        RuntimeUnavailableError, match=r"kernel 5\.4 is older than 5\.6"
    ):
        await runtime.start()


async def test_start_raises_image_message_when_boot_probe_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_healthy_sdk(monkeypatch, fail_exec=True)
    runtime = MicroVMRuntime(_settings())

    with pytest.raises(RuntimeUnavailableError, match="could not be loaded or booted"):
        await runtime.start()


async def test_start_raises_image_message_when_digest_lookup_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A `MicrosandboxError` from the post-boot digest lookup (`Image.get`)
    must translate the same way a boot-probe failure does, not escape as a
    raw SDK exception."""
    _patch_healthy_sdk(monkeypatch, fail_get=True)
    runtime = MicroVMRuntime(_settings())

    with pytest.raises(RuntimeUnavailableError, match="could not be loaded or booted"):
        await runtime.start()


async def test_health_after_successful_start_carries_digest(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_healthy_sdk(monkeypatch)
    runtime = MicroVMRuntime(_settings())

    await runtime.start()

    health = runtime.health()
    assert health.runtime == "microvm"
    assert health.image_digest == "sha256:deadbeef"
    assert health.kvm_available is True


async def test_tarball_path_selects_image_load_and_pull_policy_never(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tarball = tmp_path / "sandbox.tar"
    tarball.write_bytes(b"not a real tarball")
    fake_sandbox, fake_image = _patch_healthy_sdk(monkeypatch)
    runtime = MicroVMRuntime(_settings(sandbox_image=str(tarball)))

    await runtime.start()

    assert len(fake_image.load_calls) == 1
    assert fake_image.load_calls[0]["input_path"] == str(tarball)
    assert runtime.pull_policy == PullPolicy.NEVER
    assert fake_sandbox.create_calls[0]["pull_policy"] == PullPolicy.NEVER


async def test_reference_selects_pull_policy_if_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sandbox, fake_image = _patch_healthy_sdk(monkeypatch)
    runtime = MicroVMRuntime(_settings(sandbox_image="ghcr.io/example/sandbox:latest"))

    await runtime.start()

    assert fake_image.load_calls == []
    assert runtime.pull_policy == PullPolicy.IF_MISSING
    assert fake_sandbox.create_calls[0]["pull_policy"] == PullPolicy.IF_MISSING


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
