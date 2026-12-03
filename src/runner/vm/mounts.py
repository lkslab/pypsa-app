"""The guest env dicts, mount constructors and per-job-class mount tables.

Every bind sends the real path as its source, since microsandbox refuses a
source reached through a symlink.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
from typing import TYPE_CHECKING

from microsandbox import HostPermissions, MountConfig, MountKind

from runner import control
from runner.calls.policy import LIVE_WRITABLE_DIRS, MountPolicy
from runner.control import APP_DIR
from runner.errors import ExecutorError
from runner.sitetier import objects_path, tier_root

if TYPE_CHECKING:
    from runner.calls.call import JobClass
    from runner.exechost.settings import VmSettings
    from runner.pixi import PixiLayout

GUEST_HOME = "/home/appuser"

# Only `tool_env` puts this on PATH, so a project's own pixi.lock resolution never sees
# it.
TOOLS_BIN = "/opt/tools/.pixi/envs/default/bin"

# Small, since the scratch shadowing the app-owned state directory only hides a name.
APP_DIR_SHADOW_QUOTA_MIB = 16

# Host-side name of a workflow checkout's git directory.
GIT_DIR = ".git"

# The pre-store local cache layout, whose symlinks old workdirs still hold.
LEGACY_OUTPUT_CACHE_SUBDIR = "output-cache"

# How long stop, kill and destroy wait for a guest before the SDK forces it.
STOP_TIMEOUT = 30.0


def guest_env() -> dict[str, str]:
    """The whole guest environment for a pixi-backed VM, nothing inherited from the
    host."""
    return {
        "HOME": GUEST_HOME,
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "PYTHONUNBUFFERED": "1",
    }


def tool_env() -> dict[str, str]:
    """The tool-call VM's whole guest environment, `TOOLS_BIN` ahead of the PATH."""
    return {
        "HOME": "/tmp",  # noqa: S108 guest-side path, not a host tempfile
        "LANG": "C.UTF-8",
        "PYTHONUNBUFFERED": "1",
        "MPLBACKEND": "Agg",
        "PATH": f"{TOOLS_BIN}:/usr/local/bin:/usr/bin:/bin",
    }


def workdir_mount(
    host_path: str, quota_mib: int, *, readonly: bool = False
) -> MountConfig:
    """A bind of `host_path` onto itself in the guest, read-write unless `readonly`."""
    return MountConfig(
        kind=MountKind.BIND,
        bind=os.path.realpath(host_path),
        quota_mib=quota_mib,
        readonly=readonly,
        host_permissions=HostPermissions.MIRROR,
    )


def app_dir_shadow_mount(shadow_dir: Path) -> MountConfig:
    """A read-write, non-executable bind of a scratch dir over the app-owned state
    directory."""
    return MountConfig(
        kind=MountKind.BIND,
        bind=os.path.realpath(shadow_dir),
        quota_mib=APP_DIR_SHADOW_QUOTA_MIB,
        noexec=True,
        nosuid=True,
        nodev=True,
        host_permissions=HostPermissions.MIRROR,
    )


def readonly_mount(host_path: str) -> MountConfig:
    """A read-only, non-executable bind of `host_path` onto itself in the guest."""
    return MountConfig(
        kind=MountKind.BIND,
        bind=os.path.realpath(host_path),
        readonly=True,
        noexec=True,
        nosuid=True,
        nodev=True,
        host_permissions=HostPermissions.MIRROR,
    )


def cache_mount(
    host_path: str, quota_mib: int, *, readonly: bool = False
) -> MountConfig:
    """A quota'd bind of a shared cache directory onto itself, `readonly` for a cache
    this VM only reads.

    Creates `host_path` if missing, since microsandbox refuses a bind whose source does
    not exist.
    """
    Path(host_path).mkdir(parents=True, exist_ok=True)
    return MountConfig(
        kind=MountKind.BIND,
        bind=os.path.realpath(host_path),
        quota_mib=quota_mib,
        readonly=readonly,
        host_permissions=HostPermissions.MIRROR,
    )


def env_store_mounts(envs_dir: str, quota_mib: int) -> dict[str, MountConfig]:
    """The shared env store bound read-only, with exec for the envs' binaries."""
    return {envs_dir: cache_mount(envs_dir, quota_mib, readonly=True)}


def isolated_workdir_mounts(
    workdir: str,
    shadow_dir: Path,
    git_dir: str,
    quota_mib: int,
    *,
    readonly: bool = False,
) -> dict[str, MountConfig]:
    """The workdir with `.pypsa-app` shadowed and `.git` read-only, so the guest cannot
    plant a git hook."""
    return {
        workdir: workdir_mount(workdir, quota_mib, readonly=readonly),
        f"{workdir}/{APP_DIR}": app_dir_shadow_mount(shadow_dir),
        f"{workdir}/{GIT_DIR}": readonly_mount(git_dir),
    }


def download_cache_mounts(
    download_cache_dir: str | None, quota_mib: int
) -> dict[str, MountConfig]:
    """The shared download cache mount, empty when the cache is unset."""
    if download_cache_dir is None:
        return {}
    return {
        f"{GUEST_HOME}/.cache": cache_mount(download_cache_dir, quota_mib),
    }


# Room for the run's console log and events file.
_CONTROL_DIR_QUOTA_MIB = 4096


def run_env(settings: VmSettings) -> dict[str, str]:
    """The run VM's whole guest environment, `settings.run_env` under the guest's own
    keys."""
    return {**settings.run_env, **guest_env()}


def make_app_dir_shadow(shadow_root: Path) -> Path:
    """Create and return `<shadow_root>/app_dir`, idempotently."""
    app_dir_shadow = shadow_root / "app_dir"
    app_dir_shadow.mkdir(parents=True, exist_ok=True)
    return app_dir_shadow


def run_volumes(
    workdir: str,
    job_id: str,
    *,
    pixi: PixiLayout,
    settings: VmSettings,
    site_tier: str | None,
    shadow_root: Path,
    legacy_cache_dir: str | None = None,
) -> dict[str, MountConfig]:
    """The run VM's mount table, guest path to host bind.

    The legacy cache's `output-cache`, when it exists, is bound read-only so
    links in workdirs cached before the store still resolve.
    """
    ctl_dir = str(control.control_dir(workdir, job_id))
    volumes = isolated_workdir_mounts(
        workdir,
        shadow_root / "app_dir",
        f"{workdir}/{GIT_DIR}",
        settings.workdir_quota_mib,
    )
    volumes[ctl_dir] = MountConfig(
        kind=MountKind.BIND,
        bind=os.path.realpath(ctl_dir),
        quota_mib=_CONTROL_DIR_QUOTA_MIB,
        host_permissions=HostPermissions.MIRROR,
    )
    volumes.update(env_store_mounts(pixi.envs_dir, settings.cache_quota_mib))
    if site_tier is not None:
        # One bind, so the plugin's renames out of `tmp` stay on one filesystem.
        volumes[site_tier] = cache_mount(site_tier, settings.cache_quota_mib)
    if legacy_cache_dir is not None:
        legacy_output = str(Path(legacy_cache_dir) / LEGACY_OUTPUT_CACHE_SUBDIR)
        if Path(legacy_output).is_dir():
            volumes[legacy_output] = cache_mount(
                legacy_output, settings.cache_quota_mib, readonly=True
            )
    volumes.update(
        download_cache_mounts(settings.download_cache_dir, settings.cache_quota_mib)
    )
    return volumes


def view_mounts(views: dict[Path, Path]) -> dict[str, MountConfig]:
    """Each view directory bound read-only at its root's own guest path."""
    return {str(root): readonly_mount(str(view)) for root, view in views.items()}


def tool_volumes(
    cwd: Path,
    shadow_root: Path,
    *,
    pixi: PixiLayout,
    settings: VmSettings,
    policy: MountPolicy = MountPolicy(),
    views: dict[Path, Path] | None = None,
) -> dict[str, MountConfig]:
    """The tool-call VM's mount table for one call, creating the scratch dirs it binds.

    `.git` is mounted read-only so the model cannot plant a hook the api
    process would run, and a workdir with no checkout yet gets an empty
    read-only shadow so the guest cannot pre-plant one for a later clone. A
    read-only workdir has its `.pypsa-app` and `.git` mountpoints created
    host-side, since the guest cannot create them.
    """
    quota = settings.workdir_quota_mib
    app_dir_shadow = make_app_dir_shadow(shadow_root)
    git_dir = cwd / GIT_DIR
    if not git_dir.is_dir():
        git_dir = shadow_root / "git"
        git_dir.mkdir()
    volumes = isolated_workdir_mounts(
        str(cwd),
        app_dir_shadow,
        str(git_dir),
        quota,
        readonly=policy.workdir_readonly,
    )
    volumes.update(env_store_mounts(pixi.envs_dir, settings.cache_quota_mib))
    if views:
        volumes.update(view_mounts(views))
    if policy.workdir_readonly:
        for name in (APP_DIR, GIT_DIR):
            with contextlib.suppress(FileExistsError):
                (cwd / name).mkdir()
        for name in LIVE_WRITABLE_DIRS:
            sub = cwd / name
            with contextlib.suppress(FileExistsError):
                sub.mkdir()
            # Bind sources resolve host-side, so a symlink becomes an RW host bind.
            if sub.is_symlink() or not sub.is_dir():
                msg = f"{name} in the project is not a plain directory"
                raise ExecutorError(msg)
            # Each sub-bind carries the full quota, so total writes can reach ~3x.
            volumes[str(sub)] = workdir_mount(str(sub), quota)
    for record_path in policy.readonly_paths:
        volumes[os.path.realpath(record_path)] = readonly_mount(record_path)
    return volumes


def dryrun_volumes(
    cwd: Path,
    shadow_root: Path,
    *,
    pixi: PixiLayout,
    settings: VmSettings,
    policy: MountPolicy = MountPolicy(),
    legacy_cache_dir: str | None = None,
) -> dict[str, MountConfig]:
    """The dry-run VM's mount table, `tool_volumes` plus the download cache and the
    store's objects when set.

    The objects are bound read-only, since a dry-run that could not see them
    would dangle on the symlinks the run VM leaves in the workdir. The legacy
    cache's `output-cache`, when it exists, is bound the same way for workdirs
    cached before the store.
    """
    volumes = tool_volumes(
        cwd, shadow_root, pixi=pixi, settings=settings, policy=policy
    )
    volumes.update(
        download_cache_mounts(settings.download_cache_dir, settings.cache_quota_mib)
    )
    if settings.store_dir is not None:
        objects_dir = objects_path(tier_root(settings.store_dir))
        volumes[objects_dir] = cache_mount(
            objects_dir, settings.cache_quota_mib, readonly=True
        )
    if legacy_cache_dir is not None:
        legacy_output = str(Path(legacy_cache_dir) / LEGACY_OUTPUT_CACHE_SUBDIR)
        if Path(legacy_output).is_dir():
            volumes[legacy_output] = cache_mount(
                legacy_output, settings.cache_quota_mib, readonly=True
            )
    return volumes


def install_volumes(
    *, pixi: PixiLayout, settings: VmSettings
) -> dict[str, MountConfig]:
    """The install VM's mount table, the pixi root read-write and nothing else."""
    return {pixi.root: cache_mount(pixi.root, settings.cache_quota_mib)}


def call_volumes(  # noqa: PLR0913
    job: JobClass,
    cwd: Path,
    shadow_root: Path,
    *,
    pixi: PixiLayout,
    settings: VmSettings,
    policy: MountPolicy,
    views: dict[Path, Path] | None = None,
    legacy_cache_dir: str | None = None,
) -> dict[str, MountConfig]:
    """The mount table of the call seam's job class, `views` only for a tool call and
    `legacy_cache_dir` only for a dry-run."""
    if job == "install":
        return install_volumes(pixi=pixi, settings=settings)
    if job == "dryrun":
        return dryrun_volumes(
            cwd,
            shadow_root,
            pixi=pixi,
            settings=settings,
            policy=policy,
            legacy_cache_dir=legacy_cache_dir,
        )
    return tool_volumes(
        cwd, shadow_root, pixi=pixi, settings=settings, policy=policy, views=views
    )
