"""The pixi version the app pins, where its release assets are downloaded from,
and the lock hash that identifies an installed environment.

Assets are named `pixi-<arch>-unknown-linux-musl.tar.gz` under `<base>/v<version>/`.

`PIXI_VERSION` is bumped by hand together with the root `Dockerfile`'s
`ARG PIXI_VERSION`, which `tests/runner/test_pixi.py` keeps equal.
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from pathlib import Path

PIXI_VERSION = "0.81.0"
PIXI_RELEASE_BASE = "https://github.com/prefix-dev/pixi/releases/download"

# The files whose contents define an environment, hashed in this order.
LOCK_FILES: tuple[str, ...] = ("pixi.lock", "pixi.toml", "pyproject.toml")
ENV_MARKER_FILE = "env-lock.sha256"
ENV_READY_FILE = "ready"
REASON_NO_LOCKFILE = (
    "the workflow has no pixi.lock; environments are installed from the lockfile only"
)


def lock_hash(workdir: Path) -> str | None:
    """Return the environment's lock hash, `None` without a `pixi.lock`.

    The sha256 of the `sha256sum` listing of the `LOCK_FILES` present in
    `workdir`, which is what the Slurm setup script computes in bash.
    """
    if not (workdir / "pixi.lock").is_file():
        return None
    listing = "".join(
        f"{hashlib.sha256((workdir / name).read_bytes()).hexdigest()}  {name}\n"
        for name in LOCK_FILES
        if (workdir / name).is_file()
    )
    return hashlib.sha256(listing.encode()).hexdigest()


class PixiLayout(BaseModel):
    """Where the pixi package cache and the shared environments live.

    `cache_dir` holds pixi's package cache, `envs_dir` one environment per
    lock hash. Both sit under `root`, except for a legacy cache directory,
    which keeps its own path.
    """

    model_config = ConfigDict(frozen=True)

    root: str
    cache_dir: str
    envs_dir: str

    @classmethod
    def from_root(cls, root: str) -> PixiLayout:
        return cls(root=root, cache_dir=f"{root}/cache", envs_dir=f"{root}/envs")

    @classmethod
    def from_legacy_cache(cls, cache_dir: str) -> PixiLayout:
        """The layout for a bare `VM_PIXI_CACHE_DIR`: the store nests in it.

        The install VM binds `root` read-write, and the old cache dir's parent
        holds unrelated host data, so the root is the cache dir itself.
        """
        return cls(root=cache_dir, cache_dir=cache_dir, envs_dir=f"{cache_dir}/envs")
