"""Precompute five input datasets for the store: district heating areas, the
subsurface temperature at three depths, the final energy balances, the
greenhouse gas history and today's industrial heat demand by temperature band.

The raw files are the fork's own downloads (`data/versions.csv`), too large or
too raw to draw from directly: an 8,000-polygon GeoPackage in metres, a 90 MB
temperature voxel in Web Mercator, a 360 MB long table of Eurostat balances
and a 100 MB CRF inventory. This retrieves them in a pypsa-eur checkout at the
app's pin (and builds `resources/eurostat_energy_balances.csv` there), then
writes one small store folder per dataset:

- `dh_areas_map/dh_areas-<v>/`: `dh_areas.geojson` (areas simplified to 100 m,
  WGS84, with heat demand, area and demand density) and the fork's
  `data/district_heat_share.csv`;
- `geothermal_temperature/limberger_temperature-<v>/`:
  `geothermal_temperature.nc`, the temperature at 2, 3 and 5 km on a regular
  0.1 degree grid;
- `energy_balance_summary/eurostat_balances-<v>/`:
  `energy_balance_summary.csv`, final energy use per country, year, sector
  and carrier in TWh;
- `emission_history/eea_ghg_inventory-<v>_ghg_emissions-<v>/`:
  `emission_history.csv`, emissions per country, year, gas and sector in Mt
  (GB from the older inventory, the newer one has no UK);
- `industry_heat_demand/jrc_idees-<v>/`: `industry_heat_demand.csv`, the
  process heat of each country's industry per sector and temperature band in
  TWh a year, today's production (the fork's
  `industrial_production_per_country`) at the fork's endogenous sector ratios
  (`industry_sector_ratios_endogenous`, the Fleiter et al. 2025 band shares),
  the two resources built here by the fork's own rules.

Each folder has a manifest, its version named by the versions.csv datasets it
derives from (the app's `DatasetSpec.derived_from`). Runs inside a pypsa-eur
checkout with a pixi environment, not the app's:

    python scripts/precompute_input_tables.py \
        --fork-root $RUN --out /scratch/htc/$USER/pypsa-app/.datasets

`scripts/precompute_input_tables.sbatch` wraps it for Slurm. A version folder
that already holds its files is skipped; `--only` limits the run to some.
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
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import yaml

if TYPE_CHECKING:
    from collections.abc import Callable

    import pandas as pd

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("precompute_input_tables")

# Depths of the temperature map, in km.
DEPTHS_KM = (2, 3, 5)
GRID_DEG = 0.1
SIMPLIFY_M = 100.0
FIRST_YEAR = 1990

# Final energy use by sector: the Eurostat flows each sector sums.
SECTORS: dict[str, tuple[str, ...]] = {
    "Industry": ("FC_IND_E",),
    "Households": ("FC_OTH_HH_E",),
    "Services": ("FC_OTH_CP_E",),
    "Agriculture and fishing": ("FC_OTH_AF_E", "FC_OTH_FISH_E"),
    "Road transport": ("FC_TRA_ROAD_E",),
    "Rail": ("FC_TRA_RAIL_E",),
    "Domestic aviation": ("FC_TRA_DAVI_E",),
    "Domestic navigation": ("FC_TRA_DNAVI_E",),
    "Other": ("FC_TRA_PIPE_E", "FC_TRA_NSP_E", "FC_OTH_NSP_E"),
}
FINAL_TOTAL = "FC_E"
# Carriers: the Eurostat products each sums (a product of -1 subtracted); the
# rest of TOTAL is Other. Bioenergy is the renewables less the heat a heat pump
# or collector takes up: Eurostat's own BIOE overshoots the total in places
# (DK households 2024: 24 TWh of 48 against 8 of solid biofuels).
CARRIERS: dict[str, dict[str, int]] = {
    "Electricity": {"E7000": 1},
    "Heat": {"H8000": 1},
    "Natural gas": {"G3000": 1},
    "Oil": {"O4000XBIO": 1},
    "Coal and other solid fossil": {
        "C0000X0350-0370": 1,
        "C0350-0370": 1,
        "P1000": 1,
        "S2000": 1,
    },
    "Bioenergy": {
        "RA000": 1,
        "RA100": -1,
        "RA200": -1,
        "RA300": -1,
        "RA410": -1,
        "RA420": -1,
        "RA500": -1,
        "RA600": -1,
    },
    "Ambient, solar and geothermal heat": {"RA200": 1, "RA410": 1, "RA600": 1},
}
OTHER_CARRIER = "Other"
# A sector's carriers may overshoot its TOTAL by rounding, not by more.
OVERSHOOT_TWH = 0.01

# Emissions by sector: the CRF codes each sums (a code of -1 subtracted).
# Fugitive and other energy is what Energy (1) holds beyond the four fuel
# combustion sectors, so the sectors sum to the total even where a country's
# subsectors do not (SE 2022: 1.A.1 2.3 Mt, its children 4.8 Mt).
EMISSION_SECTORS: dict[str, dict[str, int]] = {
    "Energy industries": {"1.A.1": 1},
    "Manufacturing and construction": {"1.A.2": 1},
    "Transport": {"1.A.3": 1},
    "Buildings": {"1.A.4": 1, "1.A.4.c": -1},
    "Agriculture": {"1.A.4.c": 1, "3": 1},
    "Fugitive and other energy": {
        "1": 1,
        "1.A.1": -1,
        "1.A.2": -1,
        "1.A.3": -1,
        "1.A.4": -1,
    },
    "Industrial processes": {"2": 1},
    "Waste": {"5": 1},
    "Other": {"6": 1},
    "LULUCF": {"4": 1},
    "International aviation": {"1.D.1.a": 1},
    "International shipping": {"1.D.1.b": 1},
}
TOTAL_SECTOR = "Total emissions (UNFCCC)"
GASES = {"All greenhouse gases - (CO2 equivalent)": "ghg", "CO2": "co2"}
COUNTRY_CODES = {"UK": "GB", "EL": "GR"}


@dataclass(frozen=True)
class Job:
    dataset: str
    derived_from: tuple[str, ...]
    files: tuple[str, ...]
    build: Callable[[Path, dict[str, Path], Path], None]
    """(fork root, raw inputs by dataset, out folder) -> writes `files`."""
    targets: tuple[str, ...] = ()
    """Fork resources the build reads instead of raw files: rule outputs
    snakemake builds in the checkout, relative to its root."""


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


# The raw file each versions.csv dataset is read from, in its data folder.
RAW_FILES = {
    "dh_areas": "dh_areas.gpkg",
    "limberger_temperature": "temperature_voxel.nc",
    "eea_ghg_inventory": "UNFCCC_{version}.csv",
    "ghg_emissions": "UNFCCC_v23.csv",
}
EUROSTAT = "resources/eurostat_energy_balances.csv"


def _raw_path(name: str, source: str, version: str) -> str:
    return f"data/{name}/{source}/{version}/" + RAW_FILES[name].format(version=version)


def build_dh_areas(root: Path, raw: dict[str, Path], out: Path) -> None:
    import geopandas as gpd  # noqa: PLC0415 fork env only

    areas = gpd.read_file(raw["dh_areas"])
    if areas.crs is None or areas.crs.to_epsg() != 3035:  # noqa: PLR2004
        areas = areas.to_crs(3035)
    areas = areas[areas["Dem_GWh"].fillna(0) > 0].copy()
    areas["area_km2"] = areas.geometry.area / 1e6
    areas["density"] = areas["Dem_GWh"] / areas["area_km2"]
    areas["geometry"] = areas.geometry.simplify(SIMPLIFY_M, preserve_topology=True)
    areas = areas[~areas.geometry.is_empty]
    frame = gpd.GeoDataFrame(
        {
            "area_id": areas["Label"].astype(int),
            "country": areas["country"].astype(str).replace(COUNTRY_CODES),
            "demand_gwh": areas["Dem_GWh"].round(2),
            "area_km2": areas["area_km2"].round(3),
            "density": areas["density"].round(2),
        },
        geometry=areas.geometry.to_crs(4326),
        crs=4326,
    )
    frame.to_file(out / "dh_areas.geojson", driver="GeoJSON", COORDINATE_PRECISION=5)
    shutil.copyfile(
        root / "data/district_heat_share.csv", out / "district_heat_share.csv"
    )
    by_country = frame.groupby("country")["demand_gwh"].agg(["count", "sum"])
    log.info(
        "dh areas: %d areas, %.0f TWh; per country:\n%s",
        len(frame),
        frame["demand_gwh"].sum() / 1e3,
        (by_country.assign(twh=by_country["sum"] / 1e3)[["count", "twh"]])
        .round(1)
        .to_string(),
    )


def build_geothermal(root: Path, raw: dict[str, Path], out: Path) -> None:  # noqa: ARG001
    import numpy as np  # noqa: PLC0415 fork env only
    import xarray as xr  # noqa: PLC0415

    voxel = xr.open_dataset(raw["limberger_temperature"])["temperature"]
    radius = 6378137.0
    x = voxel["x"].to_numpy()
    y = voxel["y"].to_numpy()
    west, east = np.degrees(x.min() / radius), np.degrees(x.max() / radius)
    south = np.degrees(2 * np.arctan(np.exp(y.min() / radius)) - np.pi / 2)
    north = np.degrees(2 * np.arctan(np.exp(y.max() / radius)) - np.pi / 2)
    lon = np.round(np.arange(np.ceil(west / GRID_DEG), east / GRID_DEG) * GRID_DEG, 3)
    lat = np.round(np.arange(np.ceil(south / GRID_DEG), north / GRID_DEG) * GRID_DEG, 3)
    mx = xr.DataArray(np.radians(lon) * radius, dims="lon", coords={"lon": lon})
    my = xr.DataArray(
        radius * np.log(np.tan(np.pi / 4 + np.radians(lat) / 2)),
        dims="lat",
        coords={"lat": lat},
    )
    slices = []
    for depth in DEPTHS_KM:
        layer = voxel.sel(depth_m=depth * 1000.0)
        slices.append(layer.interp(x=mx, y=my, method="linear").drop_vars(["x", "y"]))
    grid = (
        xr.concat(slices, dim=xr.DataArray(list(DEPTHS_KM), dims="depth_km"))
        .drop_vars("depth_m", errors="ignore")
        .transpose("depth_km", "lat", "lon")
        .astype("float32")
    )
    grid.name = "temperature"
    grid.attrs = {"units": "degC", "source": "Limberger et al. 2014, regridded"}
    # trim the all-missing margins
    have = grid.notnull().any("depth_km")  # noqa: PD004 - xarray has no notna
    rows = np.flatnonzero(have.any("lon").to_numpy())
    cols = np.flatnonzero(have.any("lat").to_numpy())
    grid = grid.isel(lat=slice(rows[0], rows[-1] + 1), lon=slice(cols[0], cols[-1] + 1))
    grid.to_dataset().to_netcdf(
        out / "geothermal_temperature.nc",
        encoding={"temperature": {"zlib": True, "complevel": 5}},
    )
    probes = {
        "Upper Rhine Graben": (8.1, 49.0),
        "Paris Basin": (2.5, 48.7),
        "Bavarian Molasse": (11.6, 48.1),
        "Pannonian Basin": (19.5, 46.9),
        "Larderello": (10.9, 43.2),
        "Southern Sweden": (14.5, 57.5),
        "Finland": (25.0, 62.0),
    }
    lines = [
        f"{name}: "
        + ", ".join(f"{d} km {float(probe.sel(depth_km=d)):.0f} C" for d in DEPTHS_KM)
        for name, (lo, la) in probes.items()
        for probe in [grid.sel(lon=lo, lat=la, method="nearest")]
    ]
    log.info(
        "temperature grid %s, %.1f%% cells with data; probes:\n%s",
        dict(grid.sizes),
        100 * float(grid.notnull().mean()),  # noqa: PD004 - xarray has no notna
        "\n".join(lines),
    )


def _combine(wide: pd.DataFrame, recipes: dict[str, dict[str, int]]) -> pd.DataFrame:
    """Each recipe's signed sum of `wide`'s columns (a missing one counts 0)."""
    import pandas as pd  # noqa: PLC0415 fork env only

    return pd.DataFrame(
        {
            name: sum(
                (sign * wide[code] for code, sign in recipe.items() if code in wide),
                start=pd.Series(0.0, index=wide.index),
            )
            for name, recipe in recipes.items()
        }
    )


def build_energy_balance(root: Path, raw: dict[str, Path], out: Path) -> None:  # noqa: ARG001
    import pandas as pd  # noqa: PLC0415 fork env only

    flows = {code for codes in SECTORS.values() for code in codes} | {FINAL_TOTAL}
    products = {code for recipe in CARRIERS.values() for code in recipe} | {"TOTAL"}
    table = pd.concat(
        chunk[
            chunk["nrg_bal"].isin(flows)
            & chunk["siec"].isin(products)
            & (chunk["year"] >= FIRST_YEAR)
        ]
        for chunk in pd.read_csv(raw["eurostat_balances"], chunksize=2_000_000)
    )
    table = table[~table["country"].str.startswith("EU")]
    sector_of = {code: s for s, codes in SECTORS.items() for code in codes}
    use = table[table["nrg_bal"] != FINAL_TOTAL].assign(
        sector=lambda t: t["nrg_bal"].map(sector_of)
    )
    keys = ["country", "year", "sector"]
    wide = use.pivot_table(
        index=keys, columns="siec", values="value", aggfunc="sum", fill_value=0.0
    )
    carriers = _combine(wide, CARRIERS).clip(lower=0.0)
    carriers[OTHER_CARRIER] = (wide["TOTAL"] - carriers.sum(axis=1)).clip(lower=0.0)
    summary = (
        carriers.reset_index()
        .melt(id_vars=keys, var_name="carrier", value_name="twh")
        .query("twh > 0")
        .sort_values([*keys, "carrier"])
    )
    summary["twh"] = summary["twh"].round(4)
    summary.to_csv(out / "energy_balance_summary.csv", index=False)
    # the sectors and carriers should sum to Eurostat's final energy use
    final = (
        table[(table["nrg_bal"] == FINAL_TOTAL) & (table["siec"] == "TOTAL")]
        .groupby(["country", "year"])["value"]
        .sum()
    )
    ours = summary.groupby(["country", "year"])["twh"].sum()
    gap = ((ours - final) / final).abs().dropna()
    gap = gap[final.reindex(gap.index) > 1]
    over = (
        wide["TOTAL"] - _combine(wide, CARRIERS).clip(lower=0.0).sum(axis=1)
    ) < -OVERSHOOT_TWH
    latest = summary["year"].max()
    log.info(
        "balances: %d rows, years %d-%d; worst sum gap %.2f%% (%s); %d rows whose "
        "carriers overshoot TOTAL; %d final use: all countries %.0f TWh, DE %.0f, "
        "FR %.0f",
        len(summary),
        summary["year"].min(),
        latest,
        100 * gap.max(),
        gap.idxmax(),
        int(over.sum()),
        latest,
        ours.xs(latest, level="year").sum(),
        ours.get(("DE", latest), float("nan")),
        ours.get(("FR", latest), float("nan")),
    )


def _inventory(path: Path, encoding: str) -> pd.DataFrame:
    import pandas as pd  # noqa: PLC0415 fork env only

    codes = {code for recipe in EMISSION_SECTORS.values() for code in recipe}
    frame = pd.read_csv(
        path,
        encoding=encoding,
        usecols=[
            "Country_code",
            "Pollutant_name",
            "Sector_code",
            "Sector_name",
            "Year",
            "emissions",
        ],
        dtype={"Year": str},
        low_memory=False,
    )
    frame = frame[
        frame["Pollutant_name"].isin(GASES)
        & (frame["Sector_code"].isin(codes) | (frame["Sector_name"] == TOTAL_SECTOR))
        & frame["Year"].str.fullmatch(r"\d{4}")
    ].copy()
    frame["year"] = frame["Year"].astype(int)
    frame["gas"] = frame["Pollutant_name"].map(GASES)
    frame["country"] = frame["Country_code"].replace(COUNTRY_CODES)
    frame["emissions"] = pd.to_numeric(frame["emissions"], errors="coerce").fillna(0.0)
    return frame[frame["year"] >= FIRST_YEAR]


def build_emissions(root: Path, raw: dict[str, Path], out: Path) -> None:  # noqa: ARG001
    import pandas as pd  # noqa: PLC0415 fork env only

    latest = _inventory(raw["eea_ghg_inventory"], "utf-8-sig")
    older = _inventory(raw["ghg_emissions"], "latin-1")
    latest = latest[~latest["country"].str.startswith("EU")]
    older = older[~older["country"].str.startswith("EU")]
    # the newer release has no UK: take it from the older one
    missing = sorted(set(older["country"]) - set(latest["country"]))
    frame = pd.concat([latest, older[older["country"].isin(missing)]])
    keys = ["country", "year", "gas"]
    codes = frame[frame["Sector_name"] != TOTAL_SECTOR]
    wide = codes.pivot_table(
        index=keys,
        columns="Sector_code",
        values="emissions",
        aggfunc="sum",
        fill_value=0.0,
    )
    sectors = _combine(wide, EMISSION_SECTORS) / 1e3
    table = (
        sectors.reset_index()
        .melt(id_vars=keys, var_name="sector", value_name="mt")
        .sort_values([*keys, "sector"])
    )
    table["mt"] = table["mt"].round(4)
    table = table[table["mt"] != 0]
    table.to_csv(out / "emission_history.csv", index=False)
    # the domestic sectors should sum to the inventory's total without LULUCF
    domestic = table[
        ~table["sector"].isin(
            ["LULUCF", "International aviation", "International shipping"]
        )
    ]
    ours = domestic.groupby(keys)["mt"].sum()
    total = (
        frame[frame["Sector_name"] == TOTAL_SECTOR].groupby(keys)["emissions"].sum()
        / 1e3
    )
    gap = ((ours - total) / total).abs().dropna()
    gap = gap[total.reindex(gap.index) > 1]
    ghg = ours.xs("ghg", level="gas")
    last = int(table["year"].max())
    log.info(
        "emissions: %d rows, %d countries (%s from the older release), years "
        "%d-%d; worst sector-sum gap %.2f%% (%s); GHG without LULUCF: all "
        "countries 1990 %.0f Mt, DE 1990 %.0f, DE %d %.0f, GB 2018 %.0f",
        len(table),
        table["country"].nunique(),
        ", ".join(missing) or "none",
        table["year"].min(),
        last,
        100 * gap.max(),
        gap.idxmax(),
        ghg.xs(1990, level="year").sum(),
        ghg.get(("DE", 1990), float("nan")),
        last,
        ghg.get(("DE", last), float("nan")),
        ghg.get(("GB", 2018), float("nan")),
    )


# A JRC-IDEES process to the sector the heat plot stacks, named as the
# industrial sites map names its sectors (`inputs/industry.py`).
INDUSTRY_SECTORS: dict[str, str] = {
    "Electric arc": "Iron and steel",
    "Integrated steelworks": "Iron and steel",
    "DRI + Electric arc": "Iron and steel",
    "Other chemicals": "Chemicals",
    "Pharmaceutical products etc.": "Chemicals",
    "Ammonia": "Chemicals",
    "HVC": "Chemicals",
    "HVC (mechanical recycling)": "Chemicals",
    "HVC (chemical recycling)": "Chemicals",
    "Chlorine": "Chemicals",
    "Methanol": "Chemicals",
    "Cement": "Cement and lime",
    "Ceramics & other NMM": "Glass, ceramics and other minerals",
    "Glass production": "Glass, ceramics and other minerals",
    "Pulp production": "Pulp and paper",
    "Paper production": "Pulp and paper",
    "Printing and media reproduction": "Pulp and paper",
    "Food, beverages and tobacco": "Food and drink",
    "Alumina production": "Non-ferrous metals",
    "Aluminium - primary production": "Non-ferrous metals",
    "Aluminium - secondary production": "Non-ferrous metals",
    "Other non-ferrous metals": "Non-ferrous metals",
}
OTHER_INDUSTRY = "Other industry"
HEAT_BANDS = ("heat<100", "heat100-200", "heat200-500", "heat500+")
RATIOS = "resources/industry_sector_ratios_endogenous.csv"
PRODUCTION = "resources/industrial_production_per_country.csv"


def build_industry_heat(root: Path, raw: dict[str, Path], out: Path) -> None:  # noqa: ARG001
    """Country x sector x band in TWh a year: the band rows of the endogenous
    sector ratios (MWh per tonne, per country and process) times today's
    production (kt a year per country and process)."""
    import pandas as pd  # noqa: PLC0415 fork env only

    ratios = pd.read_csv(root / RATIOS, header=[0, 1], index_col=0)
    ratios = ratios.drop(index="MWh/t", errors="ignore")  # the unit row
    ratios = ratios.apply(pd.to_numeric, errors="coerce").fillna(0.0)
    bands = ratios.reindex([b for b in HEAT_BANDS if b in ratios.index])
    production = pd.read_csv(root / PRODUCTION, index_col=0)
    production = production.apply(pd.to_numeric, errors="coerce").fillna(0.0)
    rows = []
    for (country, process), ratio in bands.items():
        if country not in production.index or process not in production.columns:
            continue
        kt = float(production.loc[country, process])
        if kt <= 0:
            continue
        sector = INDUSTRY_SECTORS.get(process, OTHER_INDUSTRY)
        for band, mwh_per_t in ratio.items():
            twh = kt * 1e3 * float(mwh_per_t) / 1e6
            if twh > 0:
                rows.append((country, sector, band, twh))
    table = (
        pd.DataFrame(rows, columns=["country", "sector", "band", "twh"])
        .groupby(["country", "sector", "band"], as_index=False)["twh"]
        .sum()
        .sort_values(["country", "sector", "band"])
    )
    table["twh"] = table["twh"].round(4)
    table.to_csv(out / "industry_heat_demand.csv", index=False)
    per_band = table.groupby("band")["twh"].sum()
    de = table[table["country"] == "DE"].groupby("band")["twh"].sum()
    log.info(
        "industry heat: %d rows, %d countries; all countries %s TWh; DE %s TWh",
        len(table),
        table["country"].nunique(),
        {b: round(float(per_band.get(b, 0.0)), 1) for b in HEAT_BANDS},
        {b: round(float(de.get(b, 0.0)), 1) for b in HEAT_BANDS},
    )


JOBS = (
    Job(
        "dh_areas_map",
        ("dh_areas",),
        ("dh_areas.geojson", "district_heat_share.csv"),
        build_dh_areas,
    ),
    Job(
        "geothermal_temperature",
        ("limberger_temperature",),
        ("geothermal_temperature.nc",),
        build_geothermal,
    ),
    Job(
        "energy_balance_summary",
        ("eurostat_balances",),
        ("energy_balance_summary.csv",),
        build_energy_balance,
    ),
    Job(
        "emission_history",
        ("eea_ghg_inventory", "ghg_emissions"),
        ("emission_history.csv",),
        build_emissions,
    ),
    Job(
        "industry_heat_demand",
        ("jrc_idees",),
        ("industry_heat_demand.csv",),
        build_industry_heat,
        targets=(RATIOS, PRODUCTION),
    ),
)


def _retrieve(root: Path, targets: list[str], cores: int) -> None:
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


def _publish(job: Job, version: str, root: Path, staged: Path, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    entries = []
    for name in job.files:
        path = folder / name
        part = folder / f".{name}.part"
        shutil.copyfile(staged / name, part)
        part.replace(path)
        entries.append(
            {"name": name, "size": path.stat().st_size, "sha256": _sha256(path)}
        )
    manifest = {
        "dataset": job.dataset,
        "version": version,
        "source": "backend",
        "url": str(folder),
        "origin": "precompute",
        "fork_pin": _fork_pin(root),
        "fetched_at": datetime.now(UTC).isoformat(),
        "files": entries,
    }
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2))
    log.info("%s %s written to %s", job.dataset, version, folder)


def precompute(root: Path, out_root: Path, cores: int, only: set[str]) -> None:
    config = yaml.safe_load((root / "config/config.default.yaml").read_text())
    versions = _versions(root, config)
    pending: list[tuple[Job, str, Path]] = []
    for job in JOBS:
        if only and job.dataset not in only:
            continue
        missing = [name for name in job.derived_from if name not in versions]
        if missing:
            msg = f"the fork at {root} names no version of {', '.join(missing)}"
            raise SystemExit(msg)
        version = "_".join(f"{n}-{versions[n][1]}" for n in job.derived_from)
        folder = out_root / job.dataset / version
        if (
            all((folder / f).is_file() for f in job.files)
            and (folder / "manifest.json").is_file()
        ):
            log.info("%s %s complete, skipped", job.dataset, version)
            continue
        pending.append((job, version, folder))
    if not pending:
        return
    raw: dict[str, Path] = {}
    targets: set[str] = set()
    for job, _, _ in pending:
        targets.update(job.targets)
        for name in job.derived_from:
            source, version = versions[name]
            if name == "eurostat_balances":
                raw[name] = root / EUROSTAT
            elif name in RAW_FILES:
                raw[name] = root / _raw_path(name, source, version)
    targets.update(str(p.relative_to(root)) for p in raw.values())
    _retrieve(root, sorted(targets), cores)
    for job, version, folder in pending:
        with tempfile.TemporaryDirectory(dir=out_root) as tmp:
            staged = Path(tmp)
            job.build(root, raw, staged)
            _publish(job, version, root, staged, folder)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--fork-root", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--cores", type=int, default=2)
    parser.add_argument(
        "--only", nargs="*", default=[], choices=[j.dataset for j in JOBS]
    )
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    precompute(args.fork_root.resolve(), args.out, args.cores, set(args.only))
    log.info("done")


if __name__ == "__main__":
    main()
