"""Unit tests for `runner.vmguest`'s pure mount constructors and `guest_env`.

`vmguest.py` imports `microsandbox` at module level (like `transports/microvm.py`),
so these tests are still gated on `pytest.importorskip("microsandbox")` since
they build real SDK types (`MountConfig`). `boot_probe` lives in
`runner.vmlifecycle` (see `test_vmlifecycle.py`), the one module that calls
`Sandbox.create`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

if TYPE_CHECKING:
    from pathlib import Path

pytest.importorskip("microsandbox")

from runner import vmguest


def test_guest_env_has_exactly_four_keys_with_home_the_guest_home() -> None:
    env = vmguest.guest_env()

    assert env == {
        "HOME": vmguest.GUEST_HOME,
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "PYTHONUNBUFFERED": "1",
    }


def test_env_store_mounts_bind_the_envs_dir_read_only_with_exec(
    tmp_path: Path,
) -> None:
    envs = str(tmp_path / "pixi" / "envs")

    mounts = vmguest.env_store_mounts(envs, 256)

    assert list(mounts) == [envs]
    mount = mounts[envs]
    assert mount.bind == envs
    assert mount.readonly is True
    assert mount.noexec is not True
    assert mount.quota_mib == 256
    assert mount.host_permissions == vmguest.HostPermissions.MIRROR
    assert (tmp_path / "pixi" / "envs").is_dir()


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


def test_cache_mount_readonly_is_readonly_with_the_quota(tmp_path: Path) -> None:
    cache = str(tmp_path / "output")
    mount = vmguest.cache_mount(cache, 512, readonly=True)

    assert mount.bind == cache
    assert mount.readonly is True
    assert mount.quota_mib == 512


def test_cache_mount_defaults_to_read_write(tmp_path: Path) -> None:
    mount = vmguest.cache_mount(str(tmp_path / "pixi"), 1024)

    assert mount.readonly is False
    assert mount.quota_mib == 1024


def test_cache_mount_creates_a_missing_host_dir(tmp_path: Path) -> None:
    """A fresh data volume holds no caches, and microsandbox refuses a bind
    whose source is missing."""
    cache = tmp_path / "data" / "pixi-cache"

    vmguest.cache_mount(str(cache), 1024)

    assert cache.is_dir()


def test_isolated_workdir_mounts_bind_git_readonly_and_the_shadow_writable(
    tmp_path: Path,
) -> None:
    shadow = tmp_path / "shadow"
    mounts = vmguest.isolated_workdir_mounts(
        "/work/p", shadow, "/real/git", quota_mib=64
    )

    assert list(mounts) == ["/work/p", "/work/p/.pypsa-app", "/work/p/.git"]
    assert mounts["/work/p"].readonly is False
    assert mounts["/work/p"].quota_mib == 64
    assert mounts["/work/p/.pypsa-app"].bind == str(shadow)
    assert mounts["/work/p/.pypsa-app"].readonly is False
    assert mounts["/work/p/.git"].bind == "/real/git"
    assert mounts["/work/p/.git"].readonly is True


def test_isolated_workdir_mounts_readonly_makes_the_workdir_readonly(
    tmp_path: Path,
) -> None:
    mounts = vmguest.isolated_workdir_mounts(
        "/work/p", tmp_path / "shadow", "/real/git", quota_mib=64, readonly=True
    )

    assert mounts["/work/p"].readonly is True
    assert mounts["/work/p/.pypsa-app"].readonly is False


def test_download_cache_mounts_is_empty_when_unset() -> None:
    assert vmguest.download_cache_mounts(None, 128) == {}


def test_download_cache_mounts_binds_the_guest_home_cache(tmp_path: Path) -> None:
    cache = str(tmp_path / "dl")
    mounts = vmguest.download_cache_mounts(cache, 128)

    assert list(mounts) == [f"{vmguest.GUEST_HOME}/.cache"]
    assert mounts[f"{vmguest.GUEST_HOME}/.cache"].bind == cache
    assert mounts[f"{vmguest.GUEST_HOME}/.cache"].quota_mib == 128
