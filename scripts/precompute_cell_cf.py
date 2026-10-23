"""Precompute the capacity factor per weather cell for the dataset store.

pypsa-eur averages a weather cell's capacity factor into each region's profile
and never keeps the cell values; the input maps draw them. This computes them
the way `build_renewable_profiles` does (`cutout.wind`/`cutout.pv` with
`capacity_factor=True`, the fork's default turbine or panel per technology
and its correction factor) for every cutout given, over the cutout's whole
time span, and writes one `capacity_factor_<tech>.nc` per technology into
`<out>/cell_capacity_factor/<cutout name>/` with a manifest. The app's store
pulls that folder from the backend (`services/datasets/fetch.py`).

Runs inside a pypsa-eur pixi environment (it needs atlite), not the app's:

    $RUN/.pixi/envs/default/bin/python scripts/precompute_cell_cf.py \
        --fork-root $RUN --out /scratch/htc/$USER/pypsa-app/.datasets \
        --cutouts /scratch/htc/$USER/cutouts/*.nc

`scripts/precompute_cell_cf.sbatch` wraps it for Slurm. A cutout whose
version folder already holds every file is skipped.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import atlite  # type: ignore[import-not-found]
import yaml

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("precompute_cell_cf")

DATASET = "cell_capacity_factor"
TECHS = ("onwind", "offwind-ac", "offwind-dc", "offwind-float", "solar", "solar-hsat")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fork_pin(root: Path) -> str:
    try:
        out = subprocess.run(  # noqa: S603 fixed argv
            ["git", "-C", str(root), "rev-parse", "HEAD"],  # noqa: S607 git from PATH
            capture_output=True,
            text=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return out.stdout.strip()


def capacity_factor(
    cutout: Any, params: dict[str, Any], dask_kwargs: dict[str, Any]
) -> tuple[Any, str]:
    """The time-mean capacity factor per cell for one technology's params, and
    the turbine or panel it used."""
    resource = dict(params["resource"])
    resource["show_progress"] = False
    key = next(k for k in ("panel", "turbine") if k in resource)
    models = resource[key]
    if isinstance(models, dict):
        models = models[next(iter(models))]
    resource[key] = models
    method = resource.pop("method")
    factor = params.get("correction_factor", 1.0)
    data = getattr(cutout, method)(
        capacity_factor=True, dask_kwargs=dask_kwargs, **resource
    )
    return factor * data, str(models)


def precompute(
    cutout_path: Path,
    config: dict[str, Any],
    out_root: Path,
    pin: str,
    techs: tuple[str, ...],
    nprocesses: int,
) -> None:
    name = cutout_path.stem
    folder = out_root / DATASET / name
    wanted = [folder / f"capacity_factor_{tech}.nc" for tech in techs]
    if all(path.is_file() for path in wanted) and (folder / "manifest.json").is_file():
        log.info("%s complete, skipped", name)
        return
    folder.mkdir(parents=True, exist_ok=True)
    cutout = atlite.Cutout(str(cutout_path))
    dask_kwargs = {"scheduler": "threads", "num_workers": nprocesses}
    for tech, path in zip(techs, wanted, strict=True):
        if path.is_file():
            continue
        start = time.time()
        params = config["renewable"][tech]
        data, model = capacity_factor(cutout, params, dask_kwargs)
        array = data.astype("float32").rename("capacity_factor")
        array.attrs.update(
            {
                "cutout": name,
                "technology": tech,
                "model": model,
                "correction_factor": float(params.get("correction_factor", 1.0)),
                "fork_pin": pin,
                "units": "p.u.",
            }
        )
        part = path.with_name(f".{path.name}.part")
        array.to_netcdf(part)
        part.replace(path)
        log.info("%s %s in %.0f s", name, tech, time.time() - start)
    manifest = {
        "dataset": DATASET,
        "version": name,
        "source": "backend",
        "url": str(folder),
        "origin": "precompute",
        "fetched_at": datetime.now(UTC).isoformat(),
        "files": [
            {"name": path.name, "size": path.stat().st_size, "sha256": _sha256(path)}
            for path in wanted
        ],
    }
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--fork-root", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--cutouts", required=True, nargs="+", type=Path)
    parser.add_argument("--techs", nargs="*", default=list(TECHS))
    parser.add_argument("--nprocesses", type=int, default=4)
    args = parser.parse_args()
    config = yaml.safe_load((args.fork_root / "config/config.default.yaml").read_text())
    pin = _fork_pin(args.fork_root)
    for cutout_path in args.cutouts:
        precompute(
            cutout_path, config, args.out, pin, tuple(args.techs), args.nprocesses
        )
    log.info("done")


if __name__ == "__main__":
    main()
