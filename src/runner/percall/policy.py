"""The mount policy of a per-call request and the path checks enforcing it."""

from collections.abc import Mapping
from pathlib import PurePosixPath

from pydantic import BaseModel, ConfigDict, field_validator

from runner.control import APP_DIR
from runner.percall.errors import ExecutorError

GIT_DIR = ".git"

# Pixi's env and Snakemake's lock/metadata.
LIVE_WRITABLE_DIRS: tuple[str, ...] = (".pixi", ".snakemake")


def _check_absolute(paths: tuple[str, ...]) -> tuple[str, ...]:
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

    readonly_paths: tuple[str, ...] = ()
    writable_paths: tuple[str, ...] = ()
    # A run is live, so the workdir is read-only apart from `LIVE_WRITABLE_DIRS`.
    workdir_readonly: bool = False

    @field_validator("readonly_paths", "writable_paths")
    @classmethod
    def _absolute(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _check_absolute(value)


class WriteRefusedError(ExecutorError):
    """The execution environment refused a `write_text`. `detail` names the path."""


def _refuse(detail: str) -> None:
    raise WriteRefusedError(detail)


def _check_relative(rel: str, what: str) -> tuple[str, ...]:
    """The segments of a workdir-relative path, refusing absolute and `..` ones."""
    path = PurePosixPath(rel)
    if path.is_absolute() or ".." in path.parts:
        _refuse(f"{what} {rel!r} was refused: the path must stay inside the project.")
    return path.parts


def check_write_path(policy: MountPolicy, rel: str) -> None:
    """Refuse a workdir-relative write the policy forbids."""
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
