"""Unit tests for `runner.vmguest`'s pure mount constructors and `guest_env`.

These tests build real SDK types (`MountConfig`). `boot_probe` lives in
`runner.vmlifecycle` (see `test_vmlifecycle.py`), the one module that calls
`Sandbox.create`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from microsandbox import Action, DestGroup, Destination

if TYPE_CHECKING:
    from pathlib import Path

from runner import vmguest


def test_public_network_allows_only_public_egress_and_fails_denied_connections() -> (
    None
):
    network = vmguest.public_network()

    assert network.policy.default_egress == Action.DENY
    allowed = {
        rule.destination
        for rule in network.policy.rules
        if rule.action == Action.ALLOW and rule.port is None
    }
    assert allowed == {Destination.group(DestGroup.PUBLIC)}
    # A denied connection must fail, never get the SDK's own HTTP denial page,
    # which a `curl` probe would read as the address being reachable.
    assert network.http is not None
    assert network.http.deny_response is False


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


@pytest.fixture
def linked(tmp_path: Path) -> tuple[Path, Path]:
    """`(real, link)`, a symlink to a real directory holding `sub/`."""
    real = tmp_path / "real"
    (real / "sub").mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(real)
    return real, link


def test_workdir_mount_binds_the_real_path_through_a_symlinked_parent(
    linked: tuple[Path, Path],
) -> None:
    real, link = linked

    mount = vmguest.workdir_mount(str(link / "sub"), 64)

    assert mount.bind == str((real / "sub").resolve())


def test_app_dir_shadow_mount_binds_the_real_path_through_a_symlinked_parent(
    linked: tuple[Path, Path],
) -> None:
    real, link = linked

    mount = vmguest.app_dir_shadow_mount(link / "sub")

    assert mount.bind == str((real / "sub").resolve())


def test_readonly_mount_binds_the_real_path_through_a_symlinked_parent(
    linked: tuple[Path, Path],
) -> None:
    real, link = linked

    mount = vmguest.readonly_mount(str(link / "sub"))

    assert mount.bind == str((real / "sub").resolve())


def test_cache_mount_binds_and_creates_the_real_dir_through_a_symlinked_parent(
    linked: tuple[Path, Path],
) -> None:
    real, link = linked

    mount = vmguest.cache_mount(str(link / "new"), 64)

    assert mount.bind == str((real / "new").resolve())
    assert (real / "new").is_dir()


def test_isolated_workdir_mounts_keep_the_symlinked_keys_but_bind_real_paths(
    linked: tuple[Path, Path], tmp_path: Path
) -> None:
    real, link = linked
    workdir = str(link / "sub")
    (real / "sub" / ".git").mkdir()

    mounts = vmguest.isolated_workdir_mounts(
        workdir, link / "sub", f"{workdir}/.git", quota_mib=64
    )

    assert list(mounts) == [workdir, f"{workdir}/.pypsa-app", f"{workdir}/.git"]
    real_sub = str((real / "sub").resolve())
    assert mounts[workdir].bind == real_sub
    assert mounts[f"{workdir}/.pypsa-app"].bind == real_sub
    assert mounts[f"{workdir}/.git"].bind == f"{real_sub}/.git"
