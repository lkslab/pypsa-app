"""The mount policy of one per-call request, and the path checks that
enforce it where no mount table exists.

`MountPolicy` travels with every `Executor` call. The microVM executor
turns it into binds; `LocalExecutor` (`unsafe-process`) has no mount table,
so it enforces the same policy by refusing calls and checking write paths
with `check_write_path` and `check_stage`.
"""

from collections.abc import Mapping
from pathlib import PurePosixPath

from pydantic import BaseModel, ConfigDict, field_validator

from runner.control import APP_DIR

GIT_DIR = ".git"

# Sub-dirs of a read-only workdir that stay writable: pixi's env and
# Snakemake's lock/metadata.
LIVE_WRITABLE_DIRS: tuple[str, ...] = (".pixi", ".snakemake")


def _check_absolute(paths: list[str]) -> list[str]:
    for raw in paths:
        path = PurePosixPath(raw)
        if not path.is_absolute():
            msg = f"mount path must be absolute: {raw!r}"
            raise ValueError(msg)
        if ".." in path.parts:
            msg = f"mount path must not contain '..': {raw!r}"
            raise ValueError(msg)
    return paths


class MountPolicy(BaseModel):
    """Which host paths a call may see and whether the workdir is writable."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    # Absolute host paths, bound read-only.
    readonly_paths: list[str] = []
    # Absolute host paths, bound read-write.
    writable_paths: list[str] = []
    # A run is live on the project: the workdir is read-only apart from
    # `LIVE_WRITABLE_DIRS`.
    workdir_readonly: bool = False

    @field_validator("readonly_paths", "writable_paths")
    @classmethod
    def _absolute(cls, value: list[str]) -> list[str]:
        return _check_absolute(value)


def _refuse(detail: str) -> None:
    # Imported here: executor.py imports this module for the default policy.
    from runner.percall.executor import WriteRefusedError  # noqa: PLC0415

    raise WriteRefusedError(detail)


def _check_relative(rel: str, what: str) -> tuple[str, ...]:
    """The segments of a workdir-relative path, refusing absolute and `..` ones."""
    path = PurePosixPath(rel)
    if path.is_absolute() or ".." in path.parts:
        _refuse(f"{what} {rel!r} was refused: the path must stay inside the project.")
    return path.parts


def check_write_path(policy: MountPolicy, rel: str) -> None:
    """Refuse a workdir-relative write the policy forbids.

    `.git` and the app dir are never writable. Under `workdir_readonly`
    only `LIVE_WRITABLE_DIRS` are.
    """
    parts = _check_relative(rel, "The write to")
    first = parts[0] if parts else ""
    if first in {GIT_DIR, APP_DIR}:
        _refuse(f"The write to {rel!r} was refused: {first} is read-only.")
    if policy.workdir_readonly and first not in LIVE_WRITABLE_DIRS:
        _refuse(
            f"The write to {rel!r} was refused: a run is live on this project, "
            "so only .pixi and .snakemake are writable until it finishes."
        )


def check_stage(stage: Mapping[str, str] | None) -> None:
    """Refuse staged inputs outside the app dir, the one place staging may write."""
    for rel in stage or ():
        parts = _check_relative(rel, "Staging")
        if not parts or parts[0] != APP_DIR:
            _refuse(
                f"Staging {rel!r} was refused: staged inputs belong under {APP_DIR}."
            )
