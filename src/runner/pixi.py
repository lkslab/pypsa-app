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
from typing import Any

from pydantic import BaseModel, ConfigDict

from runner.errors import EnvInstallError

PIXI_VERSION = "0.81.0"
PIXI_RELEASE_BASE = "https://github.com/prefix-dev/pixi/releases/download"

# The lock and manifest files, hashed first and in this order.
LOCK_FILES: tuple[str, ...] = ("pixi.lock", "pixi.toml", "pyproject.toml")
ENV_READY_FILE = "ready"
REASON_NO_LOCKFILE = (
    "the workflow has no pixi.lock; environments are installed from the lockfile only"
)


_DEP_TABLES = ("dependencies", "pypi-dependencies")
_SKIPPED_DIRS = frozenset({"__pycache__"})


def lock_hash(workdir: Path) -> str | None:
    """Return the environment's lock hash, `None` without a `pixi.lock`.

    Raises `EnvInstallError` as `env_files` does.
    """
    lock = workdir / "pixi.lock"
    if not (lock.is_file() or lock.is_symlink()):
        return None
    files = env_files(workdir)
    listing = "".join(
        f"{hashlib.sha256((workdir / name).read_bytes()).hexdigest()}  {name}\n"
        for name in files
    )
    return hashlib.sha256(listing.encode()).hexdigest()


def env_files(workdir: Path) -> list[str]:
    """The workdir-relative files that define the environment, lock files first.

    Raises `EnvInstallError` on a symlink or a path dependency outside the
    workdir, since these files land in a store other runs share.
    """
    files: list[str] = []
    for name in LOCK_FILES:
        if (workdir / name).is_symlink():
            msg = f"{name} in the workflow is a symlink; refusing to install from it"
            raise EnvInstallError(msg)
        if (workdir / name).is_file():
            files.append(name)
    root = workdir.resolve()
    extra: set[str] = set()
    for dep in _path_deps(workdir):
        extra.update(_dep_files(workdir, root, dep))
    return files + sorted(extra - set(files))


def _path_deps(workdir: Path) -> list[str]:
    """The `path` of every local dependency the pixi manifest declares."""
    manifest = _pixi_manifest(workdir)
    tables = [manifest]
    features = manifest.get("feature")
    if isinstance(features, dict):
        tables.extend(f for f in features.values() if isinstance(f, dict))
    for table in list(tables):
        targets = table.get("target")
        if isinstance(targets, dict):
            tables.extend(t for t in targets.values() if isinstance(t, dict))
    paths: list[str] = []
    for table in tables:
        for key in _DEP_TABLES:
            deps = table.get(key)
            if not isinstance(deps, dict):
                continue
            paths.extend(
                spec["path"]
                for spec in deps.values()
                if isinstance(spec, dict) and isinstance(spec.get("path"), str)
            )
    return paths


def _pixi_manifest(workdir: Path) -> dict[str, Any]:
    """`pixi.toml`, else `[tool.pixi]` of `pyproject.toml`, `{}` without either."""
    name = "pixi.toml" if (workdir / "pixi.toml").is_file() else "pyproject.toml"
    if not (workdir / name).is_file():
        return {}
    try:
        data = tomllib.loads((workdir / name).read_text())
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        msg = f"{name} in the workflow is not valid TOML: {exc}"
        raise EnvInstallError(msg) from exc
    if name == "pixi.toml":
        return data
    tool = data.get("tool")
    pixi = tool.get("pixi") if isinstance(tool, dict) else None
    return pixi if isinstance(pixi, dict) else {}


def _dep_files(workdir: Path, root: Path, dep: str) -> list[str]:
    """The files under path dependency `dep`, relative to `workdir`.

    A dependency on the workdir itself adds nothing: its manifest already ships.
    """
    if PurePosixPath(dep).is_absolute() or Path(dep).is_absolute():
        msg = f"path dependency {dep!r} is absolute; refusing to install from it"
        raise EnvInstallError(msg)
    norm = os.path.normpath(dep)
    if norm == os.pardir or norm.startswith(os.pardir + os.sep):
        msg = f"path dependency {dep!r} leaves the workflow; refusing to install"
        raise EnvInstallError(msg)
    if norm == os.curdir:
        return []
    base = root / norm
    if (workdir / dep).resolve() != base:
        msg = f"path dependency {dep!r} passes a symlink; refusing to install from it"
        raise EnvInstallError(msg)
    if not base.exists():
        return []
    if not base.is_dir():
        return [_regular(base, root)]
    found: list[str] = []
    for current, dirs, names in os.walk(base):
        here = Path(current)
        for name in dirs:
            if (here / name).is_symlink():
                _regular(here / name, root)
        dirs[:] = [d for d in dirs if d not in _SKIPPED_DIRS and not d.startswith(".")]
        found.extend(_regular(here / n, root) for n in names)
    return found


def _regular(path: Path, root: Path) -> str:
    """`path` relative to `root`, refused unless it is a regular file."""
    rel = path.relative_to(root).as_posix()
    if path.is_symlink():
        msg = f"{rel} in the workflow is a symlink; refusing to install from it"
        raise EnvInstallError(msg)
    if not path.is_file():
        msg = f"{rel} in the workflow is not a regular file; refusing to install"
        raise EnvInstallError(msg)
    return rel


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
