"""Unit tests for `runner.vm.mounts`, over real SDK types and temp directories."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest
from microsandbox import HostPermissions, MountKind

from runner import control
from runner.calls.policy import MountPolicy
from runner.control import APP_DIR
from runner.errors import ExecutorError
from runner.sitetier import objects_path, tier_root
from runner.vm import mounts
from tests.support.git import mark_checkout

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from runner.exechost.settings import VmSettings

WORKDIR = "/work/project"
JOB_ID = "job-1"


def test_guest_env_has_exactly_four_keys_with_home_the_guest_home() -> None:
    env = mounts.guest_env()

    assert env == {
        "HOME": mounts.GUEST_HOME,
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "PYTHONUNBUFFERED": "1",
    }


def test_env_store_mounts_bind_the_envs_dir_read_only_with_exec(
    tmp_path: Path,
) -> None:
    envs = str(tmp_path / "pixi" / "envs")

    table = mounts.env_store_mounts(envs, 256)

    assert list(table) == [envs]
    mount = table[envs]
    assert mount.bind == envs
    assert mount.readonly is True
    assert mount.noexec is not True
    assert mount.quota_mib == 256
    assert mount.host_permissions == HostPermissions.MIRROR
    assert (tmp_path / "pixi" / "envs").is_dir()


def test_app_dir_shadow_mount_carries_its_quota_and_the_three_no_flags(
    tmp_path: Path,
) -> None:
    mount = mounts.app_dir_shadow_mount(tmp_path / "shadow")

    assert mount.bind == str(tmp_path / "shadow")
    assert mount.quota_mib == mounts.APP_DIR_SHADOW_QUOTA_MIB
    assert mount.readonly is False
    assert (mount.noexec, mount.nosuid, mount.nodev) == (True, True, True)


def test_readonly_mount_is_readonly_with_the_three_no_flags_and_no_quota() -> None:
    mount = mounts.readonly_mount("/work/project/.git")

    assert mount.bind == "/work/project/.git"
    assert mount.readonly is True
    assert (mount.noexec, mount.nosuid, mount.nodev) == (True, True, True)
    assert mount.quota_mib is None


def test_cache_mount_readonly_is_readonly_with_the_quota(tmp_path: Path) -> None:
    cache = str(tmp_path / "output")
    mount = mounts.cache_mount(cache, 512, readonly=True)

    assert mount.bind == cache
    assert mount.readonly is True
    assert mount.quota_mib == 512


def test_cache_mount_defaults_to_read_write(tmp_path: Path) -> None:
    mount = mounts.cache_mount(str(tmp_path / "pixi"), 1024)

    assert mount.readonly is False
    assert mount.quota_mib == 1024


def test_cache_mount_creates_a_missing_host_dir(tmp_path: Path) -> None:
    """A missing cache source is created, since microsandbox refuses a bind without one."""
    cache = tmp_path / "data" / "pixi-cache"

    mounts.cache_mount(str(cache), 1024)

    assert cache.is_dir()


def test_isolated_workdir_mounts_bind_git_readonly_and_the_shadow_writable(
    tmp_path: Path,
) -> None:
    shadow = tmp_path / "shadow"
    table = mounts.isolated_workdir_mounts("/work/p", shadow, "/real/git", quota_mib=64)

    assert list(table) == ["/work/p", "/work/p/.pypsa-app", "/work/p/.git"]
    assert table["/work/p"].readonly is False
    assert table["/work/p"].quota_mib == 64
    assert table["/work/p/.pypsa-app"].bind == str(shadow)
    assert table["/work/p/.pypsa-app"].readonly is False
    assert table["/work/p/.git"].bind == "/real/git"
    assert table["/work/p/.git"].readonly is True


def test_isolated_workdir_mounts_readonly_makes_the_workdir_readonly(
    tmp_path: Path,
) -> None:
    table = mounts.isolated_workdir_mounts(
        "/work/p", tmp_path / "shadow", "/real/git", quota_mib=64, readonly=True
    )

    assert table["/work/p"].readonly is True
    assert table["/work/p/.pypsa-app"].readonly is False


def test_download_cache_mounts_is_empty_when_unset() -> None:
    assert mounts.download_cache_mounts(None, 128) == {}


def test_download_cache_mounts_binds_the_guest_home_cache(tmp_path: Path) -> None:
    cache = str(tmp_path / "dl")
    table = mounts.download_cache_mounts(cache, 128)

    assert list(table) == [f"{mounts.GUEST_HOME}/.cache"]
    assert table[f"{mounts.GUEST_HOME}/.cache"].bind == cache
    assert table[f"{mounts.GUEST_HOME}/.cache"].quota_mib == 128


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

    mount = mounts.workdir_mount(str(link / "sub"), 64)

    assert mount.bind == str((real / "sub").resolve())


def test_app_dir_shadow_mount_binds_the_real_path_through_a_symlinked_parent(
    linked: tuple[Path, Path],
) -> None:
    real, link = linked

    mount = mounts.app_dir_shadow_mount(link / "sub")

    assert mount.bind == str((real / "sub").resolve())


def test_readonly_mount_binds_the_real_path_through_a_symlinked_parent(
    linked: tuple[Path, Path],
) -> None:
    real, link = linked

    mount = mounts.readonly_mount(str(link / "sub"))

    assert mount.bind == str((real / "sub").resolve())


def test_cache_mount_binds_and_creates_the_real_dir_through_a_symlinked_parent(
    linked: tuple[Path, Path],
) -> None:
    real, link = linked

    mount = mounts.cache_mount(str(link / "new"), 64)

    assert mount.bind == str((real / "new").resolve())
    assert (real / "new").is_dir()


def test_isolated_workdir_mounts_keep_the_symlinked_keys_but_bind_real_paths(
    linked: tuple[Path, Path], tmp_path: Path
) -> None:
    real, link = linked
    workdir = str(link / "sub")
    (real / "sub" / ".git").mkdir()

    table = mounts.isolated_workdir_mounts(
        workdir, link / "sub", f"{workdir}/.git", quota_mib=64
    )

    assert list(table) == [workdir, f"{workdir}/.pypsa-app", f"{workdir}/.git"]
    real_sub = str((real / "sub").resolve())
    assert table[workdir].bind == real_sub
    assert table[f"{workdir}/.pypsa-app"].bind == real_sub
    assert table[f"{workdir}/.git"].bind == f"{real_sub}/.git"


class TestRunVolumes:
    def test_seven_paths_with_every_cache_set(
        self, tmp_path: Path, vm_settings: Callable[..., VmSettings]
    ) -> None:
        settings = vm_settings(download_cache_dir=str(tmp_path / "downloads"))
        volumes = mounts.run_volumes(
            WORKDIR,
            JOB_ID,
            pixi=settings.pixi_layout,
            settings=settings,
            site_tier=str(tmp_path / "shared"),
            shadow_root=tmp_path / "shadow",
        )
        assert len(volumes) == 7
        shared = tmp_path / "shared"
        # The tier is one bind, so renames from `tmp` into `objects` never cross devices.
        assert volumes[str(shared)].bind == os.path.realpath(shared)
        assert volumes[str(shared)].readonly is False
        for sub in ("objects", "index", "tmp", "storage"):
            assert str(shared / sub) not in volumes

    def test_five_paths_without_optional_caches(
        self, tmp_path: Path, vm_settings: Callable[..., VmSettings]
    ) -> None:
        settings = vm_settings()
        volumes = mounts.run_volumes(
            WORKDIR,
            JOB_ID,
            pixi=settings.pixi_layout,
            settings=settings,
            site_tier=None,
            shadow_root=tmp_path / "shadow",
        )
        assert len(volumes) == 5

    def test_an_existing_legacy_output_cache_is_bound_read_only(
        self, tmp_path: Path, vm_settings: Callable[..., VmSettings]
    ) -> None:
        settings = vm_settings()
        legacy = tmp_path / "legacy"
        (legacy / "output-cache").mkdir(parents=True)
        volumes = mounts.run_volumes(
            WORKDIR,
            JOB_ID,
            pixi=settings.pixi_layout,
            settings=settings,
            site_tier=None,
            shadow_root=tmp_path / "shadow",
            legacy_cache_dir=str(legacy),
        )
        assert volumes[str(legacy / "output-cache")].readonly is True

    def test_a_missing_legacy_output_cache_is_not_bound(
        self, tmp_path: Path, vm_settings: Callable[..., VmSettings]
    ) -> None:
        settings = vm_settings()
        volumes = mounts.run_volumes(
            WORKDIR,
            JOB_ID,
            pixi=settings.pixi_layout,
            settings=settings,
            site_tier=None,
            shadow_root=tmp_path / "shadow",
            legacy_cache_dir=str(tmp_path / "legacy"),
        )
        assert len(volumes) == 5

    def test_env_store_is_read_only_with_exec_and_the_package_cache_is_absent(
        self, tmp_path: Path, vm_settings: Callable[..., VmSettings]
    ) -> None:
        settings = vm_settings()
        volumes = mounts.run_volumes(
            WORKDIR,
            JOB_ID,
            pixi=settings.pixi_layout,
            settings=settings,
            site_tier=None,
            shadow_root=tmp_path / "shadow",
        )
        envs = volumes[f"{tmp_path}/pixi/envs"]
        assert envs.bind == f"{tmp_path}/pixi/envs"
        assert envs.readonly is True
        assert envs.noexec is not True
        assert f"{tmp_path}/pixi/cache" not in volumes

    def test_every_entry_is_bind_mirror_with_no_override_uid(
        self, tmp_path: Path, vm_settings: Callable[..., VmSettings]
    ) -> None:
        settings = vm_settings(download_cache_dir=str(tmp_path / "downloads"))
        volumes = mounts.run_volumes(
            WORKDIR,
            JOB_ID,
            pixi=settings.pixi_layout,
            settings=settings,
            site_tier=str(tmp_path / "shared"),
            shadow_root=tmp_path / "shadow",
        )
        for mount in volumes.values():
            assert mount.kind == MountKind.BIND
            assert mount.host_permissions == HostPermissions.MIRROR
            assert mount.override_uid is None

    def test_git_dir_is_read_only(
        self, tmp_path: Path, vm_settings: Callable[..., VmSettings]
    ) -> None:
        settings = vm_settings()
        volumes = mounts.run_volumes(
            WORKDIR,
            JOB_ID,
            pixi=settings.pixi_layout,
            settings=settings,
            site_tier=None,
            shadow_root=tmp_path / "shadow",
        )
        git_mount = volumes[f"{WORKDIR}/.git"]
        assert git_mount.readonly is True
        assert git_mount.noexec is True
        assert git_mount.nosuid is True
        assert git_mount.nodev is True

    def test_control_dir_is_the_only_real_path_under_app_dir(
        self, tmp_path: Path, vm_settings: Callable[..., VmSettings]
    ) -> None:
        """`.pypsa-app` is shadowed by a scratch, only the run's control dir nested under it binding back to a real host path."""
        settings = vm_settings()
        shadow_root = tmp_path / "shadow"
        volumes = mounts.run_volumes(
            WORKDIR,
            JOB_ID,
            pixi=settings.pixi_layout,
            settings=settings,
            site_tier=None,
            shadow_root=shadow_root,
        )
        app_dir_key = f"{WORKDIR}/{control.APP_DIR}"
        control_key = str(control.control_dir(WORKDIR, JOB_ID))
        assert volumes[app_dir_key].bind == str(shadow_root / "app_dir")
        assert volumes[control_key].bind == control_key

    def test_control_dir_binds_the_real_path_through_a_symlinked_workdir(
        self, tmp_path: Path, vm_settings: Callable[..., VmSettings]
    ) -> None:
        real = tmp_path / "real"
        real.mkdir()
        link = tmp_path / "link"
        link.symlink_to(real)
        workdir = str(link / "project")
        (real / "project").mkdir()
        settings = vm_settings()

        volumes = mounts.run_volumes(
            workdir,
            JOB_ID,
            pixi=settings.pixi_layout,
            settings=settings,
            site_tier=None,
            shadow_root=tmp_path / "shadow",
        )

        control_key = str(control.control_dir(workdir, JOB_ID))
        assert volumes[control_key].bind == os.path.realpath(control_key)
        assert volumes[control_key].bind.startswith(str(real.resolve()))
        assert volumes[workdir].bind == str((real / "project").resolve())


class TestRunEnv:
    def test_exactly_four_guest_keys(
        self, vm_settings: Callable[..., VmSettings]
    ) -> None:
        env = mounts.run_env(vm_settings())
        assert env == {
            "HOME": mounts.GUEST_HOME,
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "LANG": "C.UTF-8",
            "PYTHONUNBUFFERED": "1",
        }

    def test_vm_env_added_but_never_overrides_guest_keys(
        self, vm_settings: Callable[..., VmSettings]
    ) -> None:
        env = mounts.run_env(
            vm_settings(run_env={"GRB_LICENSE_FILE": "/lic", "PATH": "/evil"})
        )
        assert env["GRB_LICENSE_FILE"] == "/lic"
        assert len(env) == 5
        assert env["PATH"] == "/usr/local/bin:/usr/bin:/bin"


def test_make_app_dir_shadow_creates_and_returns_the_child_dir(tmp_path: Path) -> None:
    shadow_root = tmp_path / "shadow"

    result = mounts.make_app_dir_shadow(shadow_root)

    assert result == shadow_root / "app_dir"
    assert result.is_dir()


def test_make_app_dir_shadow_is_idempotent_when_the_dir_already_exists(
    tmp_path: Path,
) -> None:
    shadow_root = tmp_path / "shadow"
    first = mounts.make_app_dir_shadow(shadow_root)

    second = mounts.make_app_dir_shadow(shadow_root)

    assert first == second
    assert second.is_dir()


def test_tool_volumes_mounts_the_real_git_dir_read_only(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    settings = vm_settings(workdir_quota_mib=512)
    volumes = mounts.tool_volumes(
        cwd, shadow_root, pixi=settings.pixi_layout, settings=settings
    )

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


def test_tool_volumes_shadows_a_missing_git_dir_with_an_empty_read_only_scratch(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    """No checkout yet (a provisioned project before its workflow clone), so the guest cannot pre-plant a `.git`."""
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    settings = vm_settings()
    volumes = mounts.tool_volumes(
        cwd, shadow_root, pixi=settings.pixi_layout, settings=settings
    )

    git = volumes[str(cwd / ".git")]
    assert git.bind == str(shadow_root / "git")
    assert git.readonly is True
    assert list((shadow_root / "git").iterdir()) == []
    assert not (cwd / ".git").exists()


def test_tool_volumes_every_bind_is_mirror(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    settings = vm_settings()
    volumes = mounts.tool_volumes(
        cwd, shadow_root, pixi=settings.pixi_layout, settings=settings
    )

    assert volumes
    for mount in volumes.values():
        assert mount.host_permissions == HostPermissions.MIRROR


def test_tool_volumes_adds_one_readonly_noexec_bind_per_record_path(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    record_a = tmp_path / "networks" / "a"
    record_b = tmp_path / "networks" / "b"

    settings = vm_settings(workdir_quota_mib=512)
    volumes = mounts.tool_volumes(
        cwd,
        shadow_root,
        pixi=settings.pixi_layout,
        settings=settings,
        policy=MountPolicy(readonly_paths=[str(record_a), str(record_b)]),
    )

    # Three base entries, the env store and one per path.
    assert len(volumes) == 6
    for record in (record_a, record_b):
        mount = volumes[str(record)]
        assert mount.bind == str(record)
        assert mount.readonly is True
        assert (mount.noexec, mount.nosuid, mount.nodev) == (True, True, True)
        assert mount.host_permissions == HostPermissions.MIRROR


def test_tool_volumes_mounts_a_symlinked_record_path_at_its_real_path(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    real = tmp_path / "cache" / "record"
    real.mkdir(parents=True)
    link = cwd / "results" / "base.record"
    link.parent.mkdir()
    link.symlink_to(real)

    settings = vm_settings()
    volumes = mounts.tool_volumes(
        cwd,
        shadow_root,
        pixi=settings.pixi_layout,
        settings=settings,
        policy=MountPolicy(readonly_paths=[str(link)]),
    )

    assert str(link) not in volumes
    mount = volumes[os.path.realpath(link)]
    assert mount.bind == os.path.realpath(real)
    assert mount.readonly is True


def test_tool_volumes_workdir_readonly_keeps_only_snakemake_writable(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    settings = vm_settings(workdir_quota_mib=512)
    volumes = mounts.tool_volumes(
        cwd,
        shadow_root,
        pixi=settings.pixi_layout,
        settings=settings,
        policy=MountPolicy(workdir_readonly=True),
    )

    assert volumes[str(cwd)].readonly is True
    sub = volumes[str(cwd / ".snakemake")]
    assert sub.bind == str(cwd / ".snakemake")
    assert sub.readonly is False
    assert sub.quota_mib == 512
    assert (cwd / ".snakemake").is_dir()
    assert str(cwd / ".pixi") not in volumes
    assert not (cwd / ".pixi").exists()
    assert volumes[str(cwd / ".git")].readonly is True
    assert volumes[str(cwd / APP_DIR)].readonly is False


def test_tool_volumes_workdir_readonly_creates_the_shadowed_mountpoints(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    """A read-only share leaves the guest unable to create the mountpoints, so they are created host-side."""
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    settings = vm_settings(workdir_quota_mib=512)
    volumes = mounts.tool_volumes(
        cwd,
        shadow_root,
        pixi=settings.pixi_layout,
        settings=settings,
        policy=MountPolicy(workdir_readonly=True),
    )

    assert (cwd / APP_DIR).is_dir()
    assert (cwd / ".git").is_dir()
    assert volumes[str(cwd / ".git")].bind == str(shadow_root / "git")


def test_tool_volumes_workdir_readonly_refuses_a_symlinked_sub_dir(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    target = tmp_path / "elsewhere"
    target.mkdir()
    (cwd / ".snakemake").symlink_to(target)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    settings = vm_settings(workdir_quota_mib=512)
    with pytest.raises(ExecutorError, match=r"\.snakemake.*plain directory"):
        mounts.tool_volumes(
            cwd,
            shadow_root,
            pixi=settings.pixi_layout,
            settings=settings,
            policy=MountPolicy(workdir_readonly=True),
        )


def test_tool_volumes_workdir_readonly_refuses_a_dangling_symlink_sub_dir(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    (cwd / ".snakemake").symlink_to(tmp_path / "missing")
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    settings = vm_settings(workdir_quota_mib=512)
    with pytest.raises(ExecutorError, match="plain directory"):
        mounts.tool_volumes(
            cwd,
            shadow_root,
            pixi=settings.pixi_layout,
            settings=settings,
            policy=MountPolicy(workdir_readonly=True),
        )


def test_tool_volumes_workdir_readonly_refuses_a_regular_file_sub_dir(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    (cwd / ".snakemake").write_text("x")
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    settings = vm_settings(workdir_quota_mib=512)
    with pytest.raises(ExecutorError, match=r"\.snakemake.*plain directory"):
        mounts.tool_volumes(
            cwd,
            shadow_root,
            pixi=settings.pixi_layout,
            settings=settings,
            policy=MountPolicy(workdir_readonly=True),
        )


def test_tool_volumes_defaults_keep_the_workdir_writable_with_no_sub_binds(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()

    settings = vm_settings()
    volumes = mounts.tool_volumes(
        cwd, shadow_root, pixi=settings.pixi_layout, settings=settings
    )

    assert volumes[str(cwd)].readonly is False
    assert str(cwd / ".pixi") not in volumes
    assert str(cwd / ".snakemake") not in volumes
    assert not (cwd / ".snakemake").exists()


def test_dryrun_volumes_carry_the_workdir_readonly_flags(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    vm = vm_settings(pixi_dir=str(tmp_path / "pixi"))

    volumes = mounts.dryrun_volumes(
        cwd,
        shadow_root,
        pixi=vm.pixi_layout,
        settings=vm,
        policy=MountPolicy(workdir_readonly=True),
    )

    assert volumes[str(cwd)].readonly is True
    assert volumes[str(cwd / ".snakemake")].readonly is False


def test_dryrun_volumes_bind_the_env_store_read_only_with_exec(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    vm = vm_settings(pixi_dir=str(tmp_path / "pixi"), store_dir=None)

    volumes = mounts.dryrun_volumes(cwd, shadow_root, pixi=vm.pixi_layout, settings=vm)

    envs = volumes[str(tmp_path / "pixi" / "envs")]
    assert envs.bind == str(tmp_path / "pixi" / "envs")
    assert envs.readonly is True
    assert envs.noexec is not True
    assert envs.quota_mib == vm.cache_quota_mib
    assert str(tmp_path / "pixi" / "cache") not in volumes
    # tool_volumes' own three entries plus the env store.
    assert len(volumes) == 4


def test_tool_volumes_bind_the_env_store_read_only_with_exec(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    vm = vm_settings(pixi_dir=str(tmp_path / "pixi"))

    volumes = mounts.tool_volumes(cwd, shadow_root, pixi=vm.pixi_layout, settings=vm)

    envs = volumes[str(tmp_path / "pixi" / "envs")]
    assert envs.readonly is True
    assert envs.noexec is not True
    assert str(tmp_path / "pixi" / "cache") not in volumes


def test_install_volumes_are_exactly_the_pixi_root_read_write(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    vm = vm_settings(pixi_dir=str(tmp_path / "pixi"))

    volumes = mounts.install_volumes(pixi=vm.pixi_layout, settings=vm)

    assert list(volumes) == [str(tmp_path / "pixi")]
    root = volumes[str(tmp_path / "pixi")]
    assert root.bind == str(tmp_path / "pixi")
    assert root.readonly is not True
    assert root.quota_mib == vm.cache_quota_mib


def test_every_job_class_table_binds_host_path_to_itself_with_mirror(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    vm = vm_settings(
        pixi_dir=str(tmp_path / "pixi"),
        download_cache_dir=str(tmp_path / "downloads"),
        site_tier=str(tmp_path / "cache"),
    )

    for job in ("tool", "dryrun", "install"):
        volumes = mounts.call_volumes(
            job,
            cwd,
            shadow_root,
            pixi=vm.pixi_layout,
            settings=vm,
            policy=MountPolicy(),
        )
        assert volumes
        for guest_path, mount in volumes.items():
            assert mount.host_permissions == HostPermissions.MIRROR
            if guest_path.endswith(APP_DIR) or guest_path == "/home/appuser/.cache":
                continue  # a scratch shadow and the download cache keep a guest path
            assert mount.bind == guest_path


def test_only_the_install_table_contains_the_package_cache(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    vm = vm_settings(pixi_dir=str(tmp_path / "pixi"))
    cache = str(tmp_path / "pixi" / "cache")

    for job in ("tool", "dryrun"):
        assert cache not in mounts.call_volumes(
            job,
            cwd,
            shadow_root,
            pixi=vm.pixi_layout,
            settings=vm,
            policy=MountPolicy(),
        )
    # install binds the whole pixi root, which contains the cache.
    assert str(tmp_path / "pixi") in mounts.call_volumes(
        "install",
        cwd,
        shadow_root,
        pixi=vm.pixi_layout,
        settings=vm,
        policy=MountPolicy(),
    )


def test_dryrun_volumes_adds_the_download_cache_bind_when_set(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    vm = vm_settings(
        pixi_dir=str(tmp_path / "pixi"),
        download_cache_dir=str(tmp_path / "downloads"),
        store_dir=None,
    )

    volumes = mounts.dryrun_volumes(cwd, shadow_root, pixi=vm.pixi_layout, settings=vm)

    download_mount = volumes["/home/appuser/.cache"]
    assert download_mount.bind == str(tmp_path / "downloads")
    assert download_mount.quota_mib == vm.cache_quota_mib
    assert download_mount.host_permissions == HostPermissions.MIRROR
    assert len(volumes) == 5


def test_dryrun_volumes_bind_the_store_objects_read_only(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    store_dir = tmp_path / "store"
    vm = vm_settings(pixi_dir=str(tmp_path / "pixi"), store_dir=str(store_dir))

    volumes = mounts.dryrun_volumes(cwd, shadow_root, pixi=vm.pixi_layout, settings=vm)

    output_cache = store_dir / "tier" / "objects"
    assert str(output_cache) == objects_path(tier_root(str(store_dir)))
    output_mount = volumes[str(output_cache)]
    assert output_mount.bind == str(output_cache)
    assert output_mount.readonly is True
    assert output_mount.quota_mib == vm.cache_quota_mib
    assert output_mount.host_permissions == HostPermissions.MIRROR
    # The bind target is created if missing.
    assert output_cache.is_dir()
    # tool_volumes' own three entries plus the env store and output cache.
    assert len(volumes) == 5


def test_dryrun_volumes_every_bind_is_mirror(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    vm = vm_settings(
        pixi_dir=str(tmp_path / "pixi"),
        download_cache_dir=str(tmp_path / "downloads"),
        site_tier=str(tmp_path / "cache"),
    )

    volumes = mounts.dryrun_volumes(cwd, shadow_root, pixi=vm.pixi_layout, settings=vm)

    assert volumes
    for mount in volumes.values():
        assert mount.host_permissions == HostPermissions.MIRROR


def test_guest_env_has_no_pixi_cache_dir() -> None:
    env = mounts.guest_env()

    assert env == {
        "HOME": "/home/appuser",
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "PYTHONUNBUFFERED": "1",
    }


def test_tool_volumes_mount_each_view_read_only_at_its_root_path(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    store_view = tmp_path / "store" / ".views" / "k"
    cache_view = tmp_path / "cache" / ".views" / "k"
    store_view.mkdir(parents=True)
    cache_view.mkdir(parents=True)
    views = {tmp_path / "store": store_view, tmp_path / "cache": cache_view}

    settings = vm_settings()
    volumes = mounts.tool_volumes(
        cwd, shadow_root, pixi=settings.pixi_layout, settings=settings, views=views
    )

    for root, view in views.items():
        mount = volumes[str(root)]
        assert mount.bind == os.path.realpath(view)
        assert mount.readonly is True
        assert mount.host_permissions == HostPermissions.MIRROR


def test_dryrun_and_install_volumes_carry_no_views(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    mark_checkout(cwd)
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    settings = vm_settings(store_dir=None)

    plain = mounts.tool_volumes(
        cwd, shadow_root, pixi=settings.pixi_layout, settings=settings
    )
    dryrun = mounts.dryrun_volumes(
        cwd, shadow_root, pixi=settings.pixi_layout, settings=settings
    )

    assert dryrun.keys() == plain.keys()
    assert list(
        mounts.install_volumes(pixi=settings.pixi_layout, settings=settings)
    ) == [settings.pixi_layout.root]


def test_dryrun_volumes_bind_an_existing_legacy_output_cache_read_only(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    legacy = tmp_path / "legacy"
    (legacy / "output-cache").mkdir(parents=True)
    vm = vm_settings(pixi_dir=str(tmp_path / "pixi"))

    volumes = mounts.dryrun_volumes(
        cwd,
        shadow_root,
        pixi=vm.pixi_layout,
        settings=vm,
        legacy_cache_dir=str(legacy),
    )

    mount = volumes[str(legacy / "output-cache")]
    assert mount.readonly is True
    assert mount.host_permissions == HostPermissions.MIRROR


def test_dryrun_volumes_skip_a_missing_legacy_output_cache(
    tmp_path: Path, vm_settings: Callable[..., VmSettings]
) -> None:
    cwd = tmp_path / "project"
    cwd.mkdir()
    shadow_root = tmp_path / "shadow"
    shadow_root.mkdir()
    vm = vm_settings(pixi_dir=str(tmp_path / "pixi"))

    volumes = mounts.dryrun_volumes(
        cwd,
        shadow_root,
        pixi=vm.pixi_layout,
        settings=vm,
        legacy_cache_dir=str(tmp_path / "legacy"),
    )

    assert str(tmp_path / "legacy" / "output-cache") not in volumes
    assert not (tmp_path / "legacy").exists()
