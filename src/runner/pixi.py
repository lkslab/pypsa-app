"""The pixi version the app pins, where its release assets are downloaded from,
and the lock hash that identifies an installed environment.

Assets are named `pixi-<arch>-unknown-linux-musl.tar.gz` under `<base>/v<version>/`.

`PIXI_VERSION` is bumped by hand together with the root `Dockerfile`'s
`ARG PIXI_VERSION`, which `tests/runner/test_pixi.py` keeps equal.
"""

from __future__ import annotations

import hashlib
import os
import tomllib
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict

from runner.errors import EnvInstallError

if TYPE_CHECKING:
    from collections.abc import Iterator

PIXI_VERSION = "0.81.0"
PIXI_RELEASE_BASE = "https://github.com/prefix-dev/pixi/releases/download"

# The lock and manifest files, hashed in this order before any path dependency.
LOCK_FILES: tuple[str, ...] = ("pixi.lock", "pixi.toml", "pyproject.toml")
ENV_READY_FILE = "ready"
REASON_NO_LOCKFILE = (
    "the workflow has no pixi.lock; environments are installed from the lockfile only"
)
_DEP_TABLES = ("dependencies", "pypi-dependencies")


def _manifest(workdir: Path) -> dict[str, Any]:
    """The pixi manifest, `pixi.toml` or `[tool.pixi]` of `pyproject.toml`."""
    for name in ("pixi.toml", "pyproject.toml"):
        path = workdir / name
        if not path.is_file():
            continue
        try:
            data: Any = tomllib.loads(path.read_text())
        except (tomllib.TOMLDecodeError, UnicodeDecodeError):
            # pixi refuses the manifest itself, with a better message.
            return {}
        if name == "pyproject.toml":
            data = data.get("tool", {}).get("pixi", {})
        return data if isinstance(data, dict) else {}
    return {}


def _dep_tables(table: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """The table and its `feature.*` and `target.*` tables, recursively."""
    yield table
    for key in ("feature", "target"):
        subs = table.get(key)
        if isinstance(subs, dict):
            for sub in subs.values():
                if isinstance(sub, dict):
                    yield from _dep_tables(sub)


def _path_deps(workdir: Path) -> list[Path]:
    """The workdir-relative paths of the manifest's `{path = ...}` dependencies.

    Raises `EnvInstallError` for an absolute path, one outside the workdir or
    one through a symlink, since the workflow is untrusted input.
    """
    root = workdir.resolve()
    found: set[Path] = set()
    for table in _dep_tables(_manifest(workdir)):
        for key in _DEP_TABLES:
            deps = table.get(key)
            if not isinstance(deps, dict):
                continue
            for name, spec in deps.items():
                if not isinstance(spec, dict) or not isinstance(spec.get("path"), str):
                    continue
                raw = PurePosixPath(spec["path"])
                resolved = (root / raw).resolve()
                if raw.is_absolute() or not resolved.is_relative_to(root):
                    msg = (
                        f"the pixi path dependency {name} points outside the "
                        "workflow, so it is not installed"
                    )
                    raise EnvInstallError(msg)
                if resolved != Path(os.path.normpath(root / raw)):
                    msg = (
                        f"the pixi path dependency {name} goes through a symlink, "
                        "so it is not installed"
                    )
                    raise EnvInstallError(msg)
                # The workdir itself is the manifest, which ships anyway.
                if resolved != root:
                    found.add(resolved.relative_to(root))
    return sorted(found)


def env_files(workdir: Path) -> list[str]:
    """The workdir-relative files that define an environment.

    The present `LOCK_FILES`, then every file under each path dependency,
    sorted and without `__pycache__`. Raises `EnvInstallError` for a symlink
    under a path dependency.
    """
    files = [name for name in LOCK_FILES if (workdir / name).is_file()]
    deps: set[str] = set()
    for dep in _path_deps(workdir):
        top = workdir / dep
        if top.is_file():
            deps.add(dep.as_posix())
            continue
        for dirpath, dirnames, filenames in os.walk(top):
            dirnames[:] = [d for d in dirnames if d != "__pycache__"]
            here = Path(dirpath)
            for entry in (*dirnames, *filenames):
                if (here / entry).is_symlink():
                    msg = (
                        f"a file under the pixi path dependency {dep.as_posix()} "
                        "is a symlink, so it is not installed"
                    )
                    raise EnvInstallError(msg)
            deps.update((here / f).relative_to(workdir).as_posix() for f in filenames)
    return files + sorted(deps)


def lock_hash(workdir: Path) -> str | None:
    """Return the environment's lock hash, `None` without a `pixi.lock`."""
    if not (workdir / "pixi.lock").is_file():
        return None
    listing = "".join(
        f"{hashlib.sha256((workdir / name).read_bytes()).hexdigest()}  {name}\n"
        for name in env_files(workdir)
    )
    return hashlib.sha256(listing.encode()).hexdigest()


class PixiLayout(BaseModel):
    """Where the pixi package cache and the shared environments live.

    `cache_dir` holds pixi's package cache, `envs_dir` one environment per
    lock hash. Both sit under `root`.
    """

    model_config = ConfigDict(frozen=True)

    root: str
    cache_dir: str
    envs_dir: str

    @classmethod
    def from_root(cls, root: str) -> PixiLayout:
        return cls(root=root, cache_dir=f"{root}/cache", envs_dir=f"{root}/envs")
