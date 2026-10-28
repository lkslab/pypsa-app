"""The mount policy of a per-call request."""

from pathlib import PurePosixPath

from pydantic import BaseModel, ConfigDict, field_validator

# Snakemake's lock/metadata.
LIVE_WRITABLE_DIRS: tuple[str, ...] = (".snakemake",)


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
    # A run is live, so the workdir is read-only apart from `LIVE_WRITABLE_DIRS`.
    workdir_readonly: bool = False

    @field_validator("readonly_paths")
    @classmethod
    def _absolute(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return _check_absolute(value)
