"""A full-year hourly record for the statistics scale gate.

`scripts/seed-networks/eur-validation-run.nc` is a solved PyPSA-Eur network on
24 snapshots, each weighing 365 h. The scale record tiles it to 8760 hourly
snapshots with unit weightings and no noise, so every series is its 24-step
pattern repeated 365 times: about 280M series cells, the size of a real
full-resolution record. Nothing is solved, the tiled outputs are the seed's
own.

Writing the record takes minutes, so `scale_record` builds it once into a cache
directory keyed on the seed file's hash, `pypsa.__version__` and the datarecord
build: a repeat run reuses it, and a new seed or version builds a fresh one.
"""

from __future__ import annotations

import hashlib
import json
from importlib.metadata import distribution, version
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd
import pypsa

from pypsa_app.backend.kernel.record import write_network_record

if TYPE_CHECKING:
    import pytest

__all__ = [
    "SCALE_SEED",
    "SCALE_SNAPSHOTS",
    "build_scale_network",
    "scale_key",
    "scale_record",
    "scale_record_fixture",
]

SCALE_SEED = (
    Path(__file__).resolve().parents[2]
    / "scripts"
    / "seed-networks"
    / "eur-validation-run.nc"
)
SCALE_SNAPSHOTS = 8760
# Bump when the tiling below changes what it writes, so old caches are not reused.
_RECIPE = "tile-hourly-unit-weights-v1"
_WEIGHTINGS = ("objective", "stores", "generators")


def _datarecord_build() -> str:
    """datarecord's installed git commit, or its version when it is not a git install.

    A git dependency reports a placeholder version, so only the commit tells one
    checkout from another.
    """
    direct_url = distribution("datarecord").read_text("direct_url.json")
    if direct_url:
        commit = json.loads(direct_url).get("vcs_info", {}).get("commit_id")
        if commit:
            return str(commit)[:12]
    return version("datarecord")


def scale_key() -> str:
    """The cache key: the seed's hash, pypsa and datarecord builds, the recipe."""
    digest = hashlib.sha256(SCALE_SEED.read_bytes()).hexdigest()[:16]
    pypsa_version = pypsa.__version__.replace("+", "-")
    return f"{digest}-{pypsa_version}-datarecord{_datarecord_build()}-{_RECIPE}"


def build_scale_network() -> pypsa.Network:
    """The seed network tiled to `SCALE_SNAPSHOTS` hourly snapshots, weights 1."""
    network = pypsa.Network(str(SCALE_SEED))
    steps = len(network.snapshots)
    index = pd.date_range(
        "2013-01-01", periods=SCALE_SNAPSHOTS, freq="h", name="snapshot"
    )
    pattern = np.arange(SCALE_SNAPSHOTS) % steps
    # Keep the 24-step frames and empty the originals, so `set_snapshots`
    # reindexes nothing and only one full-year copy is ever held.
    seeds = {}
    for c in network.components:
        for attr, frame in c.dynamic.items():
            if frame.shape[1]:
                seeds[c.name, attr] = frame
                c.dynamic[attr] = frame.iloc[:, :0]
    network.set_snapshots(index)
    for (component, attr), frame in seeds.items():
        network.components[component].dynamic[attr] = frame.iloc[pattern].set_axis(
            index
        )
    for column in _WEIGHTINGS:
        network.snapshot_weightings[column] = 1.0
    return network


def scale_record(cache_dir: Path) -> Path:
    """The scale record under `cache_dir`, written on first use.

    `write_network_record` renames its staging directory into place, so a
    `record` that exists is complete.
    """
    dest = cache_dir / scale_key() / "record"
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        write_network_record(build_scale_network(), dest)
    return dest


def scale_record_fixture(request: pytest.FixtureRequest) -> Path:
    """The scale record in pytest's cache, shared by the scale gate and the benchmarks.

    Both keep to the one `statistics-scale` cache directory, so a run builds
    the record once and CI restores a single cache entry.
    """
    cache = request.config.cache
    assert cache is not None
    return scale_record(cache.mkdir("statistics-scale"))
