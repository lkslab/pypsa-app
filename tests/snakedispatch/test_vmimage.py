"""Unit tests for `prepare_image`, the microsandbox SDK monkeypatched.

`vmimage.py` imports `microsandbox` lazily inside `prepare_image` itself (the
Global Constraint keeping the SDK out of a local-mode install), so these
tests patch `microsandbox.Image` directly rather than a module-level binding
in `vmimage.py`. Still gated on `pytest.importorskip("microsandbox")` since
they exercise the real SDK types (`PullPolicy`, `MicrosandboxError`).
"""

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("microsandbox")

import microsandbox
from microsandbox import ImageNotFoundError, MicrosandboxError, PullPolicy

from snakedispatch.vmimage import PreparedImage, VmImageError, prepare_image

_LOADED_TAG = "pypsa-app-sandbox:loaded"


class _FakeImageHandle:
    def __init__(self, manifest_digest: str | None) -> None:
        self.manifest_digest = manifest_digest


class _FakeImage:
    """Stand-in for `microsandbox.Image`."""

    def __init__(
        self,
        *,
        digest: str | None = "sha256:deadbeef",
        fail_get: bool = False,
        fail_get_not_found: bool = False,
    ) -> None:
        self.load_calls: list[dict[str, Any]] = []
        self.get_calls: list[str] = []
        self.digest = digest
        self.fail_get = fail_get
        self.fail_get_not_found = fail_get_not_found

    async def load(self, input_path: str, *, tag: str | None = None) -> list[Any]:
        self.load_calls.append({"input_path": input_path, "tag": tag})
        return [_FakeImageHandle(manifest_digest=self.digest)]

    async def get(self, reference: str) -> _FakeImageHandle:
        self.get_calls.append(reference)
        if self.fail_get_not_found:
            msg = "Image reference could not be resolved"
            raise ImageNotFoundError(msg)
        if self.fail_get:
            msg = "digest lookup failed"
            raise MicrosandboxError(msg)
        return _FakeImageHandle(manifest_digest=self.digest)


class _FailingLoadImage(_FakeImage):
    async def load(self, input_path: str, *, tag: str | None = None) -> list[Any]:
        del input_path, tag
        msg = "load failed"
        raise MicrosandboxError(msg)


def _patch_image(monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> _FakeImage:
    fake_image = _FakeImage(**kwargs)
    monkeypatch.setattr(microsandbox, "Image", fake_image)
    return fake_image


async def test_tarball_path_selects_image_load_and_pull_policy_never(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tarball = tmp_path / "sandbox.tar"
    tarball.write_bytes(b"not a real tarball")
    fake_image = _patch_image(monkeypatch)

    result = await prepare_image(str(tarball), loaded_tag=_LOADED_TAG)

    assert fake_image.load_calls == [{"input_path": str(tarball), "tag": _LOADED_TAG}]
    assert result == PreparedImage(
        ref=_LOADED_TAG, pull_policy=PullPolicy.NEVER, digest="sha256:deadbeef"
    )


async def test_registry_reference_selects_pull_policy_if_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_image = _patch_image(monkeypatch)

    result = await prepare_image(
        "ghcr.io/example/sandbox:latest", loaded_tag=_LOADED_TAG
    )

    assert fake_image.load_calls == []
    assert fake_image.get_calls == ["ghcr.io/example/sandbox:latest"]
    assert result == PreparedImage(
        ref="ghcr.io/example/sandbox:latest",
        pull_policy=PullPolicy.IF_MISSING,
        digest="sha256:deadbeef",
    )


async def test_sdk_error_on_load_raises_vm_image_error_naming_the_setting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tarball = tmp_path / "sandbox.tar"
    tarball.write_bytes(b"not a real tarball")
    monkeypatch.setattr(microsandbox, "Image", _FailingLoadImage())

    with pytest.raises(
        VmImageError,
        match=rf"^sandbox image {tarball} could not be loaded: MicrosandboxError$",
    ):
        await prepare_image(str(tarball), loaded_tag=_LOADED_TAG)


async def test_sdk_error_on_digest_lookup_raises_vm_image_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_image(monkeypatch, fail_get=True)

    with pytest.raises(
        VmImageError,
        match=(
            r"^sandbox image ghcr\.io/example/sandbox:latest could not be "
            r"loaded: MicrosandboxError$"
        ),
    ):
        await prepare_image("ghcr.io/example/sandbox:latest", loaded_tag=_LOADED_TAG)


async def test_registry_reference_not_yet_local_returns_digest_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`Image` has no pull operation, so a registry ref that the local store
    doesn't hold yet (the first boot with a fresh `AGENT_SANDBOX_IMAGE`) must
    resolve with `digest=None` rather than raise -- the caller's boot probe is
    what pulls it under the returned `IF_MISSING` policy."""
    fake_image = _patch_image(monkeypatch, fail_get_not_found=True)

    result = await prepare_image(
        "ghcr.io/example/sandbox:latest", loaded_tag=_LOADED_TAG
    )

    assert fake_image.load_calls == []
    assert result == PreparedImage(
        ref="ghcr.io/example/sandbox:latest",
        pull_policy=PullPolicy.IF_MISSING,
        digest=None,
    )


async def test_tarball_path_image_not_found_on_get_still_raises(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The tarball path is local by construction (just loaded), so
    `ImageNotFoundError` there is not the not-yet-pulled case the registry
    path special-cases -- it stays a `VmImageError` like any other SDK
    failure."""
    tarball = tmp_path / "sandbox.tar"
    tarball.write_bytes(b"not a real tarball")
    _patch_image(monkeypatch, fail_get_not_found=True)

    with pytest.raises(
        VmImageError,
        match=rf"^sandbox image {tarball} could not be loaded: ImageNotFoundError$",
    ):
        await prepare_image(str(tarball), loaded_tag=_LOADED_TAG)
