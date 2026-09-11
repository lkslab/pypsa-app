"""Snakemake's between-workflow cache layout, shared with the app's local flow.

`--cache` takes `nargs="*"`, so it must never be the last flag on the command
line before a bare token snakemake would otherwise read as a rule name:
`cache_args` always pairs it with `--local-storage-prefix <dir>` immediately
after, and every caller inserts the pair as a unit, before `--configfile` and
the run's own arguments. The two subdirectories this module names
(`output-cache`, `storage`) under one `cache_dir` are the same layout the
app's local flow resolves its own cache root against, so both sides agree on
where the cache lives without either one importing the other.
"""

from __future__ import annotations

from pathlib import PurePosixPath

OUTPUT_CACHE_SUBDIR = "output-cache"
STORAGE_SUBDIR = "storage"
OUTPUT_CACHE_ENV = "SNAKEMAKE_OUTPUT_CACHE"


def output_cache_path(cache_dir: str) -> str:
    """The output-cache directory under `cache_dir`."""
    return str(PurePosixPath(cache_dir) / OUTPUT_CACHE_SUBDIR)


def storage_prefix_path(cache_dir: str) -> str:
    """The local-storage-prefix directory under `cache_dir`."""
    return str(PurePosixPath(cache_dir) / STORAGE_SUBDIR)


def cache_env(cache_dir: str) -> dict[str, str]:
    """The environment variable that points Snakemake at the output cache."""
    return {OUTPUT_CACHE_ENV: output_cache_path(cache_dir)}


def cache_args(cache_dir: str) -> list[str]:
    """The snakemake CLI flags that turn on both caches, always paired."""
    return ["--cache", "--local-storage-prefix", storage_prefix_path(cache_dir)]
