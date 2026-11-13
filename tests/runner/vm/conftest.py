"""Fixtures for the `runner.vm` suites."""

from __future__ import annotations

import tempfile
from typing import TYPE_CHECKING

import pytest

from runner.exechost.settings import VmSettings
from tests.support.fakes.sdk import FakeImage, FakeSandboxSDK, install_fake_sdk

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path


@pytest.fixture
def fake_sdk(monkeypatch: pytest.MonkeyPatch) -> FakeSandboxSDK:
    """The fake `Sandbox` bound into `runner.vm.host` and `runner.vm.image`."""
    return install_fake_sdk(monkeypatch)


@pytest.fixture
def fake_image(fake_sdk: FakeSandboxSDK) -> FakeImage:
    """The fake `Image` `install_fake_sdk` bound alongside `fake_sdk`."""
    assert fake_sdk.image is not None
    return fake_sdk.image


@pytest.fixture
def vm_settings(tmp_path: Path) -> Callable[..., VmSettings]:
    """A `VmSettings` factory with fixed sizing, since the host-resolved fallbacks read Linux-only `/proc`."""

    (tmp_path / "store").mkdir(exist_ok=True)

    def _make(**overrides: object) -> VmSettings:
        fields: dict[str, object] = {
            "image": "ghcr.io/example/guest:latest",
            "pixi_dir": str(tmp_path / "pixi"),
            "store_dir": str(tmp_path / "store"),
            "run_cpus": 2,
            "run_memory_mib": 2048,
            "dryrun_cpus": 1,
            "dryrun_memory_mib": 512,
            "tool_cpus": 1,
            "tool_memory_mib": 512,
        }
        fields.update(overrides)
        return VmSettings(**fields)  # type: ignore[arg-type]

    return _make


@pytest.fixture(autouse=True)
def _shadow_root_in_tmp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Redirect the system temp directory into `tmp_path`, so no test shadows under the real one."""
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
