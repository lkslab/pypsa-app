"""Unit tests for `runner.vmlaunch`: `boot_probe`, `create_vm`'s baked-in
knobs, `require_pixi_cache_dir` and `make_app_dir_shadow`, the microsandbox
SDK monkeypatched.

`vmlaunch.py` imports `microsandbox` at module level (like `vmguest.py` and
`transports/microvm.py`), so these tests patch the names bound inside
`runner.vmlaunch` directly (`Sandbox`, `Image`), not the `microsandbox`
package itself. Still gated on `pytest.importorskip("microsandbox")` since it
exercises real SDK types (`MicrosandboxError`, `PullPolicy`, `SecurityProfile`).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

if TYPE_CHECKING:
    from pathlib import Path

pytest.importorskip("microsandbox")

from microsandbox import MicrosandboxError, PullPolicy, SecurityProfile

from runner import vmlaunch
from runner.vmimage import PreparedImage, VmImageError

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
    monkeypatch.setattr(vmlaunch, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlaunch, "Image", fake_image)
    image = PreparedImage(
        ref="pypsa-app-runner:loaded",
        pull_policy=PullPolicy.NEVER,
        digest="sha256:cafe",
    )

    result = await vmlaunch.boot_probe(image, rootfs_mib=4096)

    assert result.digest == "sha256:cafe"
    assert fake_image.get_calls == []


async def test_boot_probe_reads_the_digest_when_prepare_image_reported_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sandbox = _FakeSandboxSDK()
    fake_image = _FakeImage(digest="sha256:afterboot")
    monkeypatch.setattr(vmlaunch, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlaunch, "Image", fake_image)
    image = PreparedImage(
        ref="ghcr.io/example/sandbox:latest",
        pull_policy=PullPolicy.IF_MISSING,
        digest=None,
    )

    result = await vmlaunch.boot_probe(image, rootfs_mib=4096)

    assert result.digest == "sha256:afterboot"
    assert fake_image.get_calls == ["ghcr.io/example/sandbox:latest"]


async def test_boot_probe_destroys_the_probe_even_when_exec_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sandbox = _FakeSandboxSDK(fail_exec=True)
    fake_image = _FakeImage(digest="sha256:cafe")
    monkeypatch.setattr(vmlaunch, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlaunch, "Image", fake_image)
    image = PreparedImage(
        ref="pypsa-app-runner:loaded",
        pull_policy=PullPolicy.NEVER,
        digest="sha256:cafe",
    )

    with pytest.raises(VmImageError):
        await vmlaunch.boot_probe(image, rootfs_mib=4096)

    assert fake_sandbox.probe is not None
    assert fake_sandbox.probe.destroyed is True
    assert fake_sandbox.probe.destroy_kwargs == {
        "force": True,
        "timeout": vmlaunch.STOP_TIMEOUT,
    }


async def test_boot_probe_maps_microsandbox_error_on_create_to_vm_image_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sandbox = _FakeSandboxSDK(fail_create=True)
    fake_image = _FakeImage(digest="sha256:cafe")
    monkeypatch.setattr(vmlaunch, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlaunch, "Image", fake_image)
    image = PreparedImage(
        ref="pypsa-app-runner:loaded", pull_policy=PullPolicy.NEVER, digest=None
    )

    with pytest.raises(
        VmImageError,
        match=r"^guest image pypsa-app-runner:loaded could not be booted: MicrosandboxError$",
    ):
        await vmlaunch.boot_probe(image, rootfs_mib=4096)


# --- prepare_guest -------------------------------------------------------------


async def test_prepare_guest_resolves_then_boot_probes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`prepare_guest` is `prepare_image` + `boot_probe` in one call, the
    shape both `start()` paths need."""
    fake_sandbox = _FakeSandboxSDK()
    fake_image = _FakeImage(digest="sha256:afterload")
    monkeypatch.setattr(vmlaunch, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlaunch, "Image", fake_image)

    async def fake_prepare_image(setting: str, *, loaded_tag: str) -> PreparedImage:
        assert setting == "ghcr.io/example/runner:latest"
        return PreparedImage(
            ref=loaded_tag, pull_policy=PullPolicy.IF_MISSING, digest="sha256:cafe"
        )

    monkeypatch.setattr(vmlaunch, "prepare_image", fake_prepare_image)

    result = await vmlaunch.prepare_guest(
        "ghcr.io/example/runner:latest",
        loaded_tag="pypsa-app-runner:loaded",
        rootfs_mib=4096,
    )

    assert result == PreparedImage(
        ref="pypsa-app-runner:loaded",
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
    monkeypatch.setattr(vmlaunch, "Sandbox", fake_sandbox)

    async def fake_prepare_image(setting: str, *, loaded_tag: str) -> PreparedImage:
        del setting
        return PreparedImage(
            ref=loaded_tag, pull_policy=PullPolicy.NEVER, digest="sha256:cafe"
        )

    monkeypatch.setattr(vmlaunch, "prepare_image", fake_prepare_image)

    with pytest.raises(VmImageError, match="could not be booted"):
        await vmlaunch.prepare_guest(
            "/some/tarball.tar", loaded_tag="pypsa-app-runner:loaded", rootfs_mib=4096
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


def _spec(**overrides: Any) -> vmlaunch.VmSpec:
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
    return vmlaunch.VmSpec(**defaults)


async def test_create_vm_bakes_in_security_user_and_pull_policy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sandbox = _FakeCreateSandboxSDK()
    monkeypatch.setattr(vmlaunch, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlaunch, "Image", _FakeImageOci())
    spec = _spec()

    await vmlaunch.create_vm(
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
    monkeypatch.setattr(vmlaunch, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlaunch, "Image", _FakeImageOci())

    await vmlaunch.create_vm(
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
    monkeypatch.setattr(vmlaunch, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlaunch, "Image", _FakeImageOci())
    spec = _spec(rootfs_mib=16384)

    await vmlaunch.create_vm(
        "my-vm",
        spec,
        workdir="/work/project",
        volumes={},
        ephemeral=True,
        max_duration=None,
    )

    [call] = fake_sandbox.create_calls
    # RootDisk.managed(16384) round-tripped through the fake `Image.oci`.
    assert "16384" in call["image"]


async def test_create_vm_defaults_detached_labels_and_idle_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_sandbox = _FakeCreateSandboxSDK()
    monkeypatch.setattr(vmlaunch, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlaunch, "Image", _FakeImageOci())

    await vmlaunch.create_vm(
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
    monkeypatch.setattr(vmlaunch, "Sandbox", fake_sandbox)
    monkeypatch.setattr(vmlaunch, "Image", _FakeImageOci())

    await vmlaunch.create_vm(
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


# --- require_pixi_cache_dir -----------------------------------------------------


def test_require_pixi_cache_dir_returns_the_value_when_set() -> None:
    assert vmlaunch.require_pixi_cache_dir("/cache/pixi") == "/cache/pixi"


def test_require_pixi_cache_dir_raises_vm_config_error_when_none() -> None:
    with pytest.raises(vmlaunch.VmConfigError):
        vmlaunch.require_pixi_cache_dir(None)


# --- make_app_dir_shadow --------------------------------------------------------


def test_make_app_dir_shadow_creates_and_returns_the_child_dir(tmp_path: Path) -> None:
    shadow_root = tmp_path / "shadow"

    result = vmlaunch.make_app_dir_shadow(shadow_root)

    assert result == shadow_root / "app_dir"
    assert result.is_dir()


def test_make_app_dir_shadow_is_idempotent_when_the_dir_already_exists(
    tmp_path: Path,
) -> None:
    shadow_root = tmp_path / "shadow"
    first = vmlaunch.make_app_dir_shadow(shadow_root)

    second = vmlaunch.make_app_dir_shadow(shadow_root)

    assert first == second
    assert second.is_dir()
