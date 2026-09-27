"""Unit tests for `runner.vmguest`'s pure mount constructors and `guest_env`.

`vmguest.py` imports `microsandbox` at module level (like `transports/microvm.py`),
so these tests are still gated on `pytest.importorskip("microsandbox")` since
they build real SDK types (`MountConfig`). `boot_probe` moved to
`runner.vmlaunch` (see `test_vmlaunch.py`), the one module that calls
`Sandbox.create`, so it is no longer exercised here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

pytest.importorskip("microsandbox")

from runner import vmguest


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
