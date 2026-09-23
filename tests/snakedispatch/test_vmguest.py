"""Unit tests for `snakedispatch.vmguest`'s pure mount constructors, `guest_env`
and `boot_probe`, the microsandbox SDK monkeypatched.

`vmguest.py` imports `microsandbox` at module level (like `transports/microvm.py`),
so these tests patch the names bound inside `snakedispatch.vmguest` directly
(`Sandbox`, `Image`), not the `microsandbox` package itself. Still gated on
`pytest.importorskip("microsandbox")` since it exercises real SDK types
(`MicrosandboxError`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from pathlib import Path

pytest.importorskip("microsandbox")

from microsandbox import MicrosandboxError, PullPolicy

from snakedispatch import vmguest
from snakedispatch.vmimage import PreparedImage, VmImageError


def test_guest_env_has_exactly_five_keys_with_home_the_guest_home() -> None:
    env = vmguest.guest_env("/cache/pixi")

    assert env == {
        "HOME": vmguest.GUEST_HOME,
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "PIXI_CACHE_DIR": "/cache/pixi",
        "PYTHONUNBUFFERED": "1",
    }


def test_app_dir_shadow_mount_carries_its_quota_and_the_three_no_flags(
    tmp_path: Path,
) -> None:
    mount = vmguest.app_dir_shadow_mount(tmp_path / "shadow")

    assert mount.bind == str(tmp_path / "shadow")
    assert mount.quota_mib == vmguest.APP_DIR_SHADOW_QUOTA_MIB
    assert mount.readonly is False
    assert (mount.noexec, mount.nosuid, mount.nodev) == (True, True, True)


def test_readonly_mount_is_readonly_with_the_three_no_flags_and_no_quota() -> None:
    mount = vmguest.readonly_mount("/work/project/.git")

    assert mount.bind == "/work/project/.git"
    assert mount.readonly is True
    assert (mount.noexec, mount.nosuid, mount.nodev) == (True, True, True)
    assert mount.quota_mib is None


def test_cache_mount_readonly_is_readonly_with_the_quota() -> None:
    mount = vmguest.cache_mount("/cache/output", 512, readonly=True)

    assert mount.bind == "/cache/output"
    assert mount.readonly is True
    assert mount.quota_mib == 512


def test_cache_mount_defaults_to_read_write() -> None:
    mount = vmguest.cache_mount("/cache/pixi", 1024)

    assert mount.readonly is False
    assert mount.quota_mib == 1024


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
    monkeypatch.setattr(vmguest, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmguest, "Image", fake_image)
    image = PreparedImage(
        ref="pypsa-app-runner:loaded",
        pull_policy=PullPolicy.NEVER,
        digest="sha256:cafe",
    )

    result = await vmguest.boot_probe(image, rootfs_mib=4096)

    assert result.digest == "sha256:cafe"
    assert fake_image.get_calls == []


async def test_boot_probe_reads_the_digest_when_prepare_image_reported_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sandbox = _FakeSandboxSDK()
    fake_image = _FakeImage(digest="sha256:afterboot")
    monkeypatch.setattr(vmguest, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmguest, "Image", fake_image)
    image = PreparedImage(
        ref="ghcr.io/example/sandbox:latest",
        pull_policy=PullPolicy.IF_MISSING,
        digest=None,
    )

    result = await vmguest.boot_probe(image, rootfs_mib=4096)

    assert result.digest == "sha256:afterboot"
    assert fake_image.get_calls == ["ghcr.io/example/sandbox:latest"]


async def test_boot_probe_destroys_the_probe_even_when_exec_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sandbox = _FakeSandboxSDK(fail_exec=True)
    fake_image = _FakeImage(digest="sha256:cafe")
    monkeypatch.setattr(vmguest, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmguest, "Image", fake_image)
    image = PreparedImage(
        ref="pypsa-app-runner:loaded",
        pull_policy=PullPolicy.NEVER,
        digest="sha256:cafe",
    )

    with pytest.raises(VmImageError):
        await vmguest.boot_probe(image, rootfs_mib=4096)

    assert fake_sandbox.probe is not None
    assert fake_sandbox.probe.destroyed is True
    assert fake_sandbox.probe.destroy_kwargs == {
        "force": True,
        "timeout": vmguest.STOP_TIMEOUT,
    }


async def test_boot_probe_maps_microsandbox_error_on_create_to_vm_image_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sandbox = _FakeSandboxSDK(fail_create=True)
    fake_image = _FakeImage(digest="sha256:cafe")
    monkeypatch.setattr(vmguest, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmguest, "Image", fake_image)
    image = PreparedImage(
        ref="pypsa-app-runner:loaded", pull_policy=PullPolicy.NEVER, digest=None
    )

    with pytest.raises(
        VmImageError,
        match=r"^sandbox image pypsa-app-runner:loaded could not be booted: MicrosandboxError$",
    ):
        await vmguest.boot_probe(image, rootfs_mib=4096)
