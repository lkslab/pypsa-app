"""Which paths a snapshot leaves out and which materialise copies rather than links."""

from __future__ import annotations

from fnmatch import fnmatchcase
from posixpath import basename
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence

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
    ".pypsa-app/runs",
    *(f".snakemake/{name}" for name in _SNAKEMAKE),
)

# 2000-01-01T00:00:00Z, the mtime of a blob downloaded into the tier.
OLD_MTIME_NS = 946684800 * 10**9


def is_excluded(path: str) -> bool:
    """Whether the workdir-relative `path` is an excluded path or lies under one."""
    return any(path == ex or path.startswith(f"{ex}/") for ex in EXCLUDED)


def matches_any(path: str, patterns: Sequence[str]) -> bool:
    """Whether a pattern matches ``path`` or one of its leading directories."""
    parts = path.split("/")
    return any(
        fnmatchcase("/".join(parts[:i]), pattern)
        for pattern in patterns
        for i in range(1, len(parts) + 1)
    )


def is_copied(path: str, tracked: set[str]) -> bool:
    """Whether materialise writes `path` as a copy instead of a link into the tier."""
    return (
        path.startswith((".snakemake/", ".pypsa-app/"))
        or basename(path) == ".snakemake_timestamp"
        or path in tracked
    )
