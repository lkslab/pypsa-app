"""The guest env dicts, per-mount constructors, and quota and git-dir
constants that make up the microVM guest environment shared by the run
transport and the per-call runtime (`runner.percall.vm`).

The shared workdir triple (`isolated_workdir_mounts`) and the download-cache
bind (`download_cache_mounts`) live here; shape-specific mount entries stay
with each shape (`runner.transports.microvm`, `runner.percall.vm`).
`microsandbox` is imported eagerly here, as in `transports/microvm.py` and
`vmimage.py`. `Sandbox.create` itself, and the boot probe built on it, live in
`vmlifecycle.py`, the one module that calls it.
"""

from __future__ import annotations

import os
from pathlib import Path

from microsandbox import (
    HostPermissions,
    HttpConfig,
    MountConfig,
    MountKind,
    Network,
    NetworkProfile,
)

from runner.control import APP_DIR

GUEST_HOME = "/home/appuser"

# Where the guest image's baked pixi env (Dockerfile's `guest` stage) puts
# its `bin` dir. Only `tool_env` ever puts this on PATH; `guest_env` (the
# dry-run and run job classes) never does, so a project's own pixi.lock
# resolution never sees it.
TOOLS_BIN = "/opt/tools/.pixi/envs/default/bin"

# Write quota for the throwaway scratch that shadows the app-owned state
# directory, small since it only needs to hide a directory name, never hold
# real content.
APP_DIR_SHADOW_QUOTA_MIB = 16

# Host-side name of a workflow checkout's git directory.
GIT_DIR = ".git"

# How long stop()/kill()/destroy() wait for a guest to shut down cleanly
# before the SDK gives up and forces it.
STOP_TIMEOUT = 30.0


def public_network() -> Network:
    """Egress to the public internet only, for the install, dry-run and run
    VMs. The SDK answers a denied HTTP connection with its own denial page by
    default, so a probe of a private address would see a response; turning
    that off keeps every denied destination a failed connection.
    """
    return Network(
        policy=Network.from_profiles(NetworkProfile.PUBLIC).policy,
        http=HttpConfig(deny_response=False),
    )


def guest_env() -> dict[str, str]:
    """The whole guest environment for a pixi-backed VM (the run transport's
    run VM and the agent's dry-run runner). Nothing is inherited from the
    host process.
    """
    return {
        "HOME": GUEST_HOME,
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "PYTHONUNBUFFERED": "1",
    }


def tool_env() -> dict[str, str]:
    """The assistant's tool-call VM's whole guest environment. Nothing
    is inherited from the agent process. `TOOLS_BIN` is prepended ahead of
    the base guest PATH, so a tool-class job resolves the baked pixi env's
    Python and libraries; no other job class ever uses this."""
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
    """A bind of `host_path` onto itself in the guest, read-write unless
    `readonly`. Every bind here sends the real path as its source, since
    microsandbox refuses a source reached through a symlink."""
    return MountConfig(
        kind=MountKind.BIND,
        bind=os.path.realpath(host_path),
        quota_mib=quota_mib,
        readonly=readonly,
        host_permissions=HostPermissions.MIRROR,
    )


def app_dir_shadow_mount(shadow_dir: Path) -> MountConfig:
    """A read-write, non-executable bind of a throwaway scratch dir over the
    app-owned state directory, hiding only a directory name from the guest,
    never holding real content.
    """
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
    """A read-only, non-executable bind of `host_path` onto itself in the
    guest (`.git`, a project's network records), so the guest may read but
    never write, execute or plant a device node there.
    """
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
    """A quota'd bind of a shared cache directory (pixi, download, output)
    onto itself in the guest, `readonly` for a cache this VM only reads.

    Creates `host_path` if missing, since microsandbox refuses a bind whose
    source does not exist and a fresh data volume holds no caches yet.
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
    """The workdir, `.pypsa-app` shadowed by `shadow_dir` and `.git` read-only
    from `git_dir`, so the guest can never plant a hook host-side git runs."""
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
