"""Which paths a snapshot leaves out and which materialise copies rather than links."""

from __future__ import annotations

from posixpath import basename

_SNAKEMAKE = (
    "conda",
    "conda-archive",
    "storage",
    "locks",
    "shadow",
    "iocache",
    "source_cache",
    "auxiliary",
    "singularity",
)
EXCLUDED = (
    ".git",
    ".pixi",
    ".pypsa-app/state",
    *(f".snakemake/{name}" for name in _SNAKEMAKE),
)

# 2000-01-01T00:00:00Z, the mtime of a blob downloaded into the tier.
OLD_MTIME_NS = 946684800 * 10**9


def is_excluded(path: str) -> bool:
    """Whether the workdir-relative `path` is an excluded path or lies under one."""
    return any(path == ex or path.startswith(f"{ex}/") for ex in EXCLUDED)


def is_copied(path: str, tracked: set[str]) -> bool:
    """Whether materialise writes `path` as a copy instead of a link into the tier."""
    return (
        path.startswith((".snakemake/", ".pypsa-app/"))
        or basename(path) == ".snakemake_timestamp"
        or path in tracked
    )
