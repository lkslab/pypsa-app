"""Unit tests for `runner.vm.image`, over the fake SDK."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from microsandbox import MicrosandboxError, Network, PullPolicy, RootDisk

from runner.errors import VmImageError
from runner.vm import image as vmimage
from runner.vm.image import (
    PROBE_CPUS,
    PROBE_MEMORY_MIB,
    PreparedImage,
    boot_probe,
    prepare_guest,
    prepare_image,
)
from runner.vm.mounts import STOP_TIMEOUT
from tests.runner.vm.fake_sdk import FakeImage, FakeSandboxSDK, fake_prepared_image

if TYPE_CHECKING:
    from pathlib import Path

_LOADED_TAG = "pypsa-app-vm:loaded"
_REF = "ghcr.io/example/guest:latest"


async def test_tarball_path_selects_image_load_and_pull_policy_never(
    fake_image: FakeImage, tmp_path: Path
) -> None:
    tarball = tmp_path / "guest.tar"
    tarball.write_bytes(b"not a real tarball")

    result = await prepare_image(str(tarball), loaded_tag=_LOADED_TAG)

    assert fake_image.load_calls == [{"input_path": str(tarball), "tag": _LOADED_TAG}]
    assert result == PreparedImage(
        ref=_LOADED_TAG, pull_policy=PullPolicy.NEVER, digest="sha256:deadbeef"
    )


async def test_registry_reference_selects_pull_policy_if_missing(
    fake_image: FakeImage,
) -> None:
    result = await prepare_image(_REF, loaded_tag=_LOADED_TAG)

    assert fake_image.load_calls == []
    assert fake_image.get_calls == [_REF]
    assert result == PreparedImage(
        ref=_REF, pull_policy=PullPolicy.IF_MISSING, digest="sha256:deadbeef"
    )


async def test_sdk_error_on_load_raises_vm_image_error_naming_the_setting(
    fake_image: FakeImage, tmp_path: Path
) -> None:
    tarball = tmp_path / "guest.tar"
    tarball.write_bytes(b"not a real tarball")
    fake_image.fail_load = True

    with pytest.raises(
        VmImageError,
        match=rf"^guest image {tarball} could not be loaded: MicrosandboxError$",
    ):
        await prepare_image(str(tarball), loaded_tag=_LOADED_TAG)


async def test_sdk_error_on_digest_lookup_raises_vm_image_error(
    fake_image: FakeImage,
) -> None:
    fake_image.fail_get = True

    with pytest.raises(
        VmImageError,
        match=(
            r"^guest image ghcr\.io/example/guest:latest could not be "
            r"loaded: MicrosandboxError$"
        ),
    ):
        await prepare_image(_REF, loaded_tag=_LOADED_TAG)


async def test_registry_reference_not_yet_local_returns_digest_none(
    fake_image: FakeImage,
) -> None:
    """A registry ref missing from the local store resolves with `digest=None` rather than raising."""
    fake_image.fail_get_not_found = True

    result = await prepare_image(_REF, loaded_tag=_LOADED_TAG)

    assert fake_image.load_calls == []
    assert result == PreparedImage(
        ref=_REF, pull_policy=PullPolicy.IF_MISSING, digest=None
    )


async def test_tarball_path_image_not_found_on_get_still_raises(
    fake_image: FakeImage, tmp_path: Path
) -> None:
    """`ImageNotFoundError` on a just-loaded tarball stays a `VmImageError`."""
    tarball = tmp_path / "guest.tar"
    tarball.write_bytes(b"not a real tarball")
    fake_image.fail_get_not_found = True

    with pytest.raises(
        VmImageError,
        match=rf"^guest image {tarball} could not be loaded: ImageNotFoundError$",
    ):
        await prepare_image(str(tarball), loaded_tag=_LOADED_TAG)


async def test_boot_probe_returns_the_input_digest_when_set(
    fake_sdk: FakeSandboxSDK, fake_image: FakeImage
) -> None:
    del fake_sdk
    image = fake_prepared_image(
        _LOADED_TAG, pull_policy=PullPolicy.NEVER, digest="sha256:cafe"
    )

    result = await boot_probe(image, rootfs_mib=4096)

    assert result.digest == "sha256:cafe"
    assert fake_image.get_calls == []


async def test_boot_probe_boots_a_throwaway_vm_at_the_probe_size(
    fake_sdk: FakeSandboxSDK, fake_image: FakeImage
) -> None:
    await boot_probe(fake_prepared_image(), rootfs_mib=4096)

    [call] = fake_sdk.create_calls
    assert call["name"].startswith("boot-probe-")
    assert (call["cpus"], call["memory"]) == (PROBE_CPUS, PROBE_MEMORY_MIB)
    assert call["network"] == Network.none()
    assert call["ephemeral"] is True
    assert fake_image.oci_root_disks == [RootDisk.managed(4096)]


async def test_boot_probe_reads_the_digest_when_prepare_image_reported_none(
    fake_sdk: FakeSandboxSDK, fake_image: FakeImage
) -> None:
    del fake_sdk
    fake_image.digest = "sha256:afterboot"
    image = fake_prepared_image(_REF, digest=None)

    result = await boot_probe(image, rootfs_mib=4096)

    assert result.digest == "sha256:afterboot"
    assert fake_image.get_calls == [_REF]


async def test_boot_probe_destroys_the_probe_even_when_exec_raises(
    fake_sdk: FakeSandboxSDK, fake_image: FakeImage
) -> None:
    del fake_image
    fake_sdk.exec_error = MicrosandboxError("boot probe failed")

    with pytest.raises(VmImageError):
        await boot_probe(fake_prepared_image(), rootfs_mib=4096)

    assert fake_sdk.handles == {}


async def test_boot_probe_destroys_with_force_and_the_stop_timeout(
    fake_sdk: FakeSandboxSDK, fake_image: FakeImage
) -> None:
    del fake_image
    seen: list[dict[str, object]] = []
    real_create = fake_sdk.create

    async def create(name: str, **kwargs: object) -> object:
        handle = await real_create(name, **kwargs)
        seen.append(handle.destroy_kwargs)
        return handle

    fake_sdk.create = create  # type: ignore[method-assign]

    await boot_probe(fake_prepared_image(), rootfs_mib=4096)

    assert seen == [[{"force": True, "timeout": STOP_TIMEOUT}]]


async def test_boot_probe_maps_microsandbox_error_on_create_to_vm_image_error(
    fake_sdk: FakeSandboxSDK, fake_image: FakeImage
) -> None:
    del fake_image
    fake_sdk.create_error = MicrosandboxError
    image = fake_prepared_image(_LOADED_TAG, pull_policy=PullPolicy.NEVER, digest=None)

    with pytest.raises(
        VmImageError,
        match=r"^guest image pypsa-app-vm:loaded could not be booted: MicrosandboxError$",
    ):
        await boot_probe(image, rootfs_mib=4096)


async def test_prepare_guest_resolves_then_boot_probes(
    fake_sdk: FakeSandboxSDK, fake_image: FakeImage, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`prepare_guest` is `prepare_image` then `boot_probe`."""
    fake_image.digest = "sha256:afterload"

    async def fake_prepare_image(setting: str, *, loaded_tag: str) -> PreparedImage:
        assert setting == _REF
        return PreparedImage(
            ref=loaded_tag, pull_policy=PullPolicy.IF_MISSING, digest="sha256:cafe"
        )

    monkeypatch.setattr(vmimage, "prepare_image", fake_prepare_image)

    result = await prepare_guest(_REF, loaded_tag=_LOADED_TAG, rootfs_mib=4096)

    assert result == PreparedImage(
        ref=_LOADED_TAG, pull_policy=PullPolicy.IF_MISSING, digest="sha256:cafe"
    )
    [call] = fake_sdk.create_calls
    assert call["cpus"] == PROBE_CPUS
    assert call["memory"] == PROBE_MEMORY_MIB


async def test_prepare_guest_passes_the_probe_size_through(
    fake_sdk: FakeSandboxSDK, fake_image: FakeImage
) -> None:
    del fake_image

    await prepare_guest(
        _REF, loaded_tag=_LOADED_TAG, rootfs_mib=4096, cpus=2, memory_mib=1024
    )

    [call] = fake_sdk.create_calls
    assert (call["cpus"], call["memory"]) == (2, 1024)


async def test_prepare_guest_propagates_a_vm_image_error_from_the_probe(
    fake_sdk: FakeSandboxSDK, fake_image: FakeImage
) -> None:
    del fake_image
    fake_sdk.create_error = MicrosandboxError

    with pytest.raises(VmImageError, match="could not be booted"):
        await prepare_guest(_REF, loaded_tag=_LOADED_TAG, rootfs_mib=4096)
