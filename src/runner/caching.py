"""Snakemake's between-workflow cache layout, built into the wrapper script.

The app imports only `SNAKEMAKE_CACHE_DIRNAME`.

`cache_args` pairs `--cache` with `--local-storage-prefix <dir>`, which callers insert
as a unit.
`output-cache` is shared across runs and `storage` is scoped per `job_id`, so a
cancelled run cannot leak.
"""

from __future__ import annotations

from pathlib import PurePosixPath

OUTPUT_CACHE_SUBDIR = "output-cache"
STORAGE_SUBDIR = "storage"
OUTPUT_CACHE_ENV = "SNAKEMAKE_OUTPUT_CACHE"
# Dot-prefixed so it cannot collide with a UUID-named project dir.
SNAKEMAKE_CACHE_DIRNAME = ".snakemake-cache"


def output_cache_path(cache_dir: str) -> str:
    """The output-cache directory under `cache_dir`, shared by every run."""
    return str(PurePosixPath(cache_dir) / OUTPUT_CACHE_SUBDIR)


def storage_prefix_path(cache_dir: str, job_id: str) -> str:
    """The local-storage-prefix directory for one run, keyed by `job_id`."""
    return str(PurePosixPath(cache_dir) / STORAGE_SUBDIR / job_id)


def cache_env(cache_dir: str) -> dict[str, str]:
    """The environment variable that points Snakemake at the output cache."""
    return {OUTPUT_CACHE_ENV: output_cache_path(cache_dir)}


def cache_args(cache_dir: str, job_id: str) -> list[str]:
    """The snakemake CLI flags that turn on both caches, always paired."""
    return [
        "--cache",
        "--local-storage-prefix",
        storage_prefix_path(cache_dir, job_id),
    ]
