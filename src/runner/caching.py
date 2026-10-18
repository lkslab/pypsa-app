"""Snakemake's between-workflow cache layout, shared with the app's local flow.

`--cache` takes `nargs="*"`, so `cache_args` always pairs it with
`--local-storage-prefix <dir>` right after and callers insert the pair as a
unit, before `--configfile`. The subdirs named here (`output-cache`, `storage`)
under one `cache_dir` are the layout the runner's backend, wrapper, per-call
VM runtime and exec-host settings share, as does the app's `kernel/workdir.py`,
which imports `SNAKEMAKE_CACHE_DIRNAME`. The logger plugin cannot import
`runner`, so it duplicates `OUTPUT_CACHE_ENV` instead. `output-cache` is
shared across every run. `storage` is scoped one level deeper, per `job_id`,
so a cancelled run's leftovers (and its `.snakemake/incomplete` markers under
the old shared prefix) can never leak into the next one. The wrapper owns
removing its own subdirectory once the run exits.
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
