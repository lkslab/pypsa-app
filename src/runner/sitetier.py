"""Snakemake's between-workflow cache layout, built into the wrapper script.

The app imports only `SNAKEMAKE_CACHE_DIRNAME` and `tier_root`.

`tier_args` binds `--cache` to the `pypsa-app` storage plugin rooted at the tier root.
`objects` is shared across runs and `storage` is scoped per `job_id`, so a cancelled
run cannot leak.
"""

from __future__ import annotations

from pathlib import PurePosixPath

STORAGE_SUBDIR = "storage"
OBJECTS_SUBDIR = "objects"
INDEX_SUBDIR = "index"
TMP_SUBDIR = "tmp"
# The tier's own directory inside a store, beside the store's `.views`.
TIER_DIRNAME = "tier"
OUTPUT_CACHE_ENV = "SNAKEMAKE_OUTPUT_CACHE"
# Dot-prefixed so it cannot collide with a UUID-named project dir.
SNAKEMAKE_CACHE_DIRNAME = ".snakemake-cache"


def output_cache_url(host: str) -> str:
    """The `pypsa-app` storage plugin's query prefix for the store at `host`.

    The plugin appends `/<key><ext>`. An empty `host` keeps the bare scheme.
    """
    return f"pypsa-app://{host}"


def tier_root(store_dir: str) -> str:
    """The tier root inside `store_dir`, one directory so a run VM binds it whole."""
    return str(PurePosixPath(store_dir) / TIER_DIRNAME)


def objects_path(root: str) -> str:
    """The local tier's blob directory under `root`, shared by every run."""
    return str(PurePosixPath(root) / OBJECTS_SUBDIR)


def storage_prefix_path(site_tier: str, job_id: str) -> str:
    """The local-storage-prefix directory for one run, keyed by `job_id`."""
    return str(PurePosixPath(site_tier) / STORAGE_SUBDIR / job_id)


def tier_args(root: str, job_id: str) -> list[str]:
    """The snakemake CLI flags that bind the output cache to the tier at `root`."""
    return [
        "--cache",
        "--local-storage-prefix",
        storage_prefix_path(root, job_id),
        "--storage-pypsa-app-root",
        root,
    ]
