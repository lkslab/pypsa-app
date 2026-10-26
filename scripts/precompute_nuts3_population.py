"""Precompute the population per NUTS3 region for the dataset store.

pypsa-eur builds its NUTS3 regions with population and GDP
(`build_nuts3_shapes`) once per run, for that run's countries; the input map
draws them for any countries before a run exists. This calls the fork's own
`create_regions` for every country of its default config, with the offshore
shapes `build_offshore_shapes` cuts from the EEZ file and no bidding zones
(the default clustering is not administrative), so the numbers equal a run's
`resources/nuts3_shapes.geojson`: JRC ARDECO 2019 per NUTS 2021 region, and
OSM ADM1 regions with WorldPop for BA, MD, UA and XK.

It writes `<out>/nuts3_population/<version>/nuts3_population.geojson` with a
manifest, the version named by the NUTS and ARDECO versions the fork pins
(`eu_nuts2021-<v>_jrc_ardeco-<v>`). Each region keeps its id, name, country,
population (persons), GDP per capita, its area in km² (EPSG:3035, before the
geometry is simplified for drawing) and its geometry. The app's store pulls
the folder from the backend (`services/datasets/fetch.py`).

Runs inside a pypsa-eur pixi environment whose workdir holds the inputs
(`data/` of a run that built its shapes), not the app's:

    $RUN/.pixi/envs/default/bin/python scripts/precompute_nuts3_population.py \
        --fork-root $RUN --out /scratch/htc/$USER/pypsa-app/.datasets

`scripts/precompute_nuts3_population.sbatch` wraps it for Slurm. A version
folder that already holds the file is skipped.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import yaml

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("precompute_nuts3_population")

DATASET = "nuts3_population"
FILE = "nuts3_population.geojson"
# The versions.csv rows the version is named by, in order.
DERIVED_FROM = ("eu_nuts2021", "jrc_ardeco")
OTHER_COUNTRIES = ("BA", "MD", "UA", "XK")
EQUAL_AREA = "EPSG:3035"
# About 500 m: the map fits the shapes to its own pixel again.
SIMPLIFY_DEG = 0.005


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


def _versions(root: Path, config: dict) -> dict[str, tuple[str, str]]:
    """Each dataset's (source, version) as the default config asks for it:
    the source it names, the latest supported version unless it names one."""
    rows: dict[str, tuple[str, str]] = {}
    with (root / "data/versions.csv").open() as handle:
        for row in csv.DictReader(handle):
            asked = config["data"].get(row["dataset"], {})
            tags = row["tags"].split()
            if row["source"] != asked.get("source") or "supported" not in tags:
                continue
            wanted = asked.get("version", "latest")
            if (wanted == "latest" and "latest" in tags) or wanted == row["version"]:
                rows[row["dataset"]] = (row["source"], row["version"])
    return rows


def _input(
    root: Path, versions: dict[str, tuple[str, str]], name: str, rel: str
) -> Path:
    source, version = versions[name]
    path = root / "data" / name / source / version / rel
    if not path.exists():
        msg = f"{path} is missing: run a workflow that builds nuts3_shapes here first"
        raise SystemExit(msg)
    return path


def precompute(root: Path, out_root: Path) -> None:
    sys.path.insert(0, str(root))
    import geopandas as gpd  # noqa: PLC0415 - the pixi env's, after the path

    from scripts.build_nuts3_shapes import create_regions  # noqa: PLC0415
    from scripts.build_offshore_shapes import eez  # noqa: PLC0415

    config = yaml.safe_load((root / "config/config.default.yaml").read_text())
    versions = _versions(root, config)
    version = "_".join(f"{name}-{versions[name][1]}" for name in DERIVED_FROM)
    folder = out_root / DATASET / version
    path = folder / FILE
    if path.is_file() and (folder / "manifest.json").is_file():
        log.info("%s complete, skipped", version)
        return
    countries = list(config["countries"])
    boundaries = root / "data/osm_boundaries/build" / versions["osm_boundaries"][1]
    eez_dir = _input(root, versions, "eez", "")
    [eez_file] = sorted(eez_dir.glob("**/*.gpkg"))
    offshore = eez(str(eez_file), countries)
    regions = create_regions(
        countries,
        str(
            _input(
                root,
                versions,
                "eu_nuts2021",
                "ref-nuts-2021-01m.geojson/NUTS_RG_01M_2021_4326_LEVL_3.geojson",
            )
        ),
        *(str(boundaries / f"{c}_adm1.geojson") for c in OTHER_COUNTRIES),
        offshore,
        str(_input(root, versions, "jrc_ardeco", "ARDECO-SUVGDP.2021.table.csv")),
        str(_input(root, versions, "jrc_ardeco", "ARDECO-SNPTD.2021.table.csv")),
        None,
        str(
            _input(
                root, versions, "gdp_per_capita", "GDP_per_capita_PPP_1990_2015_v2.nc"
            )
        ),
        str(_input(root, versions, "population_count", "ppp_2019_1km_Aggregated.tif")),
    )
    frame = regions.reset_index()
    frame = gpd.GeoDataFrame(
        {
            "id": frame["index"].astype(str),
            "name": frame["name"].astype(str),
            "country": frame["country"].astype(str),
            # build_nuts3_shapes keeps thousands of persons
            "pop": (frame["pop"] * 1000).round(),
            "gdp": frame["gdp"],
            "area_km2": frame.geometry.to_crs(EQUAL_AREA).area / 1e6,
        },
        geometry=frame.geometry.simplify(SIMPLIFY_DEG, preserve_topology=True),
        crs=regions.crs,
    )
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / f".{FILE}.part"
    frame.to_file(part, driver="GeoJSON")
    part.replace(path)
    totals = frame.groupby("country")["pop"].sum() / 1e6
    log.info(
        "%d regions, %.1f M people, %.1f MB; by country (M): %s",
        len(frame),
        frame["pop"].sum() / 1e6,
        path.stat().st_size / 1e6,
        ", ".join(f"{c} {v:.2f}" for c, v in totals.items()),
    )
    manifest = {
        "dataset": DATASET,
        "version": version,
        "source": "backend",
        "url": str(folder),
        "origin": "precompute",
        "fork_pin": _fork_pin(root),
        "fetched_at": datetime.now(UTC).isoformat(),
        "files": [
            {"name": path.name, "size": path.stat().st_size, "sha256": _sha256(path)}
        ],
    }
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--fork-root", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    precompute(args.fork_root.resolve(), args.out)
    log.info("done")


if __name__ == "__main__":
    main()
