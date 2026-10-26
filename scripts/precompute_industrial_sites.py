"""Precompute the industrial sites for the dataset store.

The fork's `build_industrial_sites` locates every mining and manufacturing
site of the EU ETS with its verified emissions of the latest year (power and
heat plants left out), places Norway's oil and gas fields at their platforms
(the Norwegian Offshore Directorate's facilities) and adds Great Britain from
the NAEI point sources. The input map draws them before a run exists, so this
runs that rule once in a pypsa-eur checkout at the app's pin, for the
countries of its default config, and copies the two tables into the store
layout.

It writes `<out>/industrial_sites/<version>/industrial_sites.csv` and
`industrial_sites_left_out.csv` with a manifest, the version named by the EU
ETS data package and NAEI versions the fork pins
(`eutl_data_package-<v>_naei_point_sources-<v>`). The app's store pulls the
folder from the backend (`services/datasets/fetch.py`).

Runs inside a pypsa-eur checkout with a pixi environment, not the app's:

    python scripts/precompute_industrial_sites.py \
        --fork-root $RUN --out /scratch/htc/$USER/pypsa-app/.datasets

`scripts/precompute_industrial_sites.sbatch` wraps it for Slurm. A version
folder that already holds the files is skipped.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import os
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import yaml

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("precompute_industrial_sites")

DATASET = "industrial_sites"
FILES = ("industrial_sites.csv", "industrial_sites_left_out.csv")
# The versions.csv rows the version is named by, in order.
DERIVED_FROM = ("eutl_data_package", "naei_point_sources")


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


def _versions(root: Path, config: dict) -> dict[str, str]:
    """Each dataset's version as the default config asks for it: the source
    it names, the latest supported version unless it names one."""
    rows: dict[str, str] = {}
    with (root / "data/versions.csv").open() as handle:
        for row in csv.DictReader(handle):
            asked = config["data"].get(row["dataset"], {})
            tags = row["tags"].split()
            if row["source"] != asked.get("source") or "supported" not in tags:
                continue
            wanted = asked.get("version", "latest")
            if (wanted == "latest" and "latest" in tags) or wanted == row["version"]:
                rows[row["dataset"]] = row["version"]
    return rows


def precompute(root: Path, out_root: Path, cores: int) -> None:
    config = yaml.safe_load((root / "config/config.default.yaml").read_text())
    versions = _versions(root, config)
    missing = [name for name in DERIVED_FROM if name not in versions]
    if missing:
        msg = f"the fork at {root} names no version of {', '.join(missing)}"
        raise SystemExit(msg)
    version = "_".join(f"{name}-{versions[name]}" for name in DERIVED_FROM)
    folder = out_root / DATASET / version
    if (
        all((folder / f).is_file() for f in FILES)
        and (folder / "manifest.json").is_file()
    ):
        log.info("%s complete, skipped", version)
        return
    targets = [f"resources/{f}" for f in FILES]
    snakemake = shutil.which("snakemake") or str(
        root / ".pixi/envs/default/bin/snakemake"
    )
    subprocess.run(  # noqa: S603 fixed argv
        [
            snakemake,
            "--cores",
            str(cores),
            "--storage-cached-http-skip-remote-checks",
            *targets,
        ],
        cwd=root,
        check=True,
        env={
            **os.environ,
            "PATH": f"{root}/.pixi/envs/default/bin:{os.environ['PATH']}",
        },
    )
    folder.mkdir(parents=True, exist_ok=True)
    entries = []
    for name, target in zip(FILES, targets, strict=True):
        path = folder / name
        part = folder / f".{name}.part"
        shutil.copyfile(root / target, part)
        part.replace(path)
        entries.append(
            {"name": name, "size": path.stat().st_size, "sha256": _sha256(path)}
        )
    log.info("%s written to %s", ", ".join(FILES), folder)
    manifest = {
        "dataset": DATASET,
        "version": version,
        "source": "backend",
        "url": str(folder),
        "origin": "precompute",
        "fork_pin": _fork_pin(root),
        "fetched_at": datetime.now(UTC).isoformat(),
        "files": entries,
    }
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--fork-root", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--cores", type=int, default=2)
    args = parser.parse_args()
    precompute(args.fork_root.resolve(), args.out, args.cores)
    log.info("done")


if __name__ == "__main__":
    main()
