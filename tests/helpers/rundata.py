"""A synthetic pypsa-eur run for the input maps: the Schleswig-Holstein fixture
(`tests/fixtures/inputs/demo`) plus the weather-cell rasters, the eligibility
grid, a plant list, a base network and its busmaps, every file written on
demand so the repository keeps no binary fixtures.

The numbers are chosen to be checked: the capacity factor rises from west to
east, the availability matrix opens the west half by a third and the east
half fully with one column shut, the eligibility grid holds one open block
and one Natura block, the plants cover every kind with two turbines a
kilometre apart, the base network has lines with and without a geometry,
a DC link and a converter stub, and the renewable profiles give two of the
three regions a capacity factor and a potential (one over two resource
classes) and leave the third out of the model.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np
import pandas as pd
import xarray as xr
from pyproj import Transformer

__all__ = ["FIXTURE", "PROFILES", "RUN", "write_demo_run"]

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "inputs" / "demo"
RUN = "demo"
# The 0.3° grid over the fixture's window (7-12 E, 53-55.3 N), cell centres.
XS = np.round(np.arange(7.05, 12.0, 0.3), 2)
YS = np.round(np.arange(53.05, 55.4, 0.3), 2)
# The eligibility grid: 1 km cells in EPSG:3035 over the same window.
RES = 1000.0
# The plants: name, fuel, technology, set, MW, year, lat, lon.
PLANTS = [
    ("Wedel", "Natural Gas", "CCGT", "PP", 440.0, 2025, 53.57, 9.70),
    ("Flensburg", "Hard Coal", "Steam Turbine", "CHP", 319.0, 1978, 54.80, 9.43),
    ("Geesthacht", "Hydro", "Pumped Storage", "Store", 119.0, 1958, 53.42, 10.41),
    ("Eco One", "Battery", "Li", "Store", 100.0, 2025, 54.52, 9.55),
    ("Eco Two", "Battery", "Li", "Store", 100.0, 2025, 54.50, 9.50),
    ("Brokdorf", "Nuclear", "Steam Turbine", "PP", 1410.0, 1986, 53.85, 9.34),
    ("Kiel oil", "Oil", "Combustion Engine", "PP", 20.0, 1990, 54.33, 10.15),
    ("Husum biomass", "Bioenergy", "Combustion Engine", "CHP", 15.0, 2010, 54.48, 9.05),
    ("Deep heat", "Geothermal", "Steam Turbine", "PP", 5.0, 2015, 54.10, 9.80),
    ("Neumuenster waste", "Waste", "Steam Turbine", "CHP", 30.0, 2005, 54.07, 9.98),
    ("Something", "Other", "Steam Turbine", "PP", 12.0, 2000, 54.20, 10.60),
    ("Turbine A", "Wind", "Onshore", "PP", 3.0, 2018, 54.60, 8.90),
    ("Turbine B", "Wind", "Onshore", "PP", 3.0, 2018, 54.6004, 8.9006),  # 60 m off
    ("Butendiek", "Wind", "Offshore", "PP", 288.0, 2015, 55.02, 7.80),
    ("Solar park", "Solar", "PV", "PP", 5.0, 2020, 53.90, 10.90),
    ("Rooftop", "Solar", "PV", "PP", 0.2, 2021, 53.92, 10.92),
    ("Far away lignite", "Lignite", "Steam Turbine", "PP", 900.0, 1980, 51.0, 14.0),
]
# The base network: substations (name, lon, lat, kV) and branches.
BUSES = [
    ("s1-380", 8.9, 54.6, 380.0),
    ("s2-380", 9.6, 54.3, 380.0),
    ("s3-220", 10.1, 54.4, 220.0),
    ("s4-220", 10.6, 54.0, 220.0),
    ("s5-380", 9.3, 53.7, 380.0),
    ("s6-380", 10.9, 53.7, 380.0),
]
LINES = [
    # name, bus0, bus1, kV, MVA, km, WKT geometry ("" = straight)
    (
        "l1",
        "s1-380",
        "s2-380",
        380.0,
        1698.0,
        55.0,
        "LINESTRING (8.9 54.6, 9.2 54.5, 9.6 54.3)",
    ),
    (
        "l2",
        "s2-380",
        "s5-380",
        380.0,
        3396.0,
        70.0,
        "LINESTRING (9.6 54.3, 9.4 54.0, 9.3 53.7)",
    ),
    (
        "l3",
        "s3-220",
        "s4-220",
        220.0,
        492.0,
        55.0,
        "LINESTRING (10.1 54.4, 10.4 54.2, 10.6 54.0)",
    ),
    ("l4", "s2-380", "s3-220", 380.0, 1698.0, 35.0, "LINESTRING (9.6 54.3, 10.1 54.4)"),
    ("l5", "s5-380", "s6-380", 380.0, 6792.0, 105.0, ""),
]
LINKS = [
    ("dc1", "s1-380", "s5-380", 1400.0, "LINESTRING (8.9 54.6, 8.8 54.1, 9.3 53.7)"),
    ("conv1", "s2-380", "s3-220", 600.0, "LINESTRING (9.6 54.3, 9.601 54.301)"),
]
BUSMAP_SIMPLIFY = {
    "s1-380": "s1-380",
    "s2-380": "s1-380",
    "s3-220": "s3-220",
    "s4-220": "s3-220",
    "s5-380": "s5-380",
}
BUSMAP_CLUSTER = {"s1-380": "DE0 0AC", "s3-220": "DE0 0AC", "s5-380": "DE0 8AC"}
# The profiles: per bus, (mean capacity factor, MW, km to shore) per resource
# class. DE0 8AC is under the run's minimums, so not in the onshore file.
PROFILES: dict[str, dict[str, list[tuple[float, float, float]]]] = {
    "onwind": {
        "DE0 0AC": [(0.30, 2000.0, 0.0)],
        "DE0 7AC": [(0.30, 1000.0, 0.0), (0.20, 3000.0, 0.0)],  # 22.5% over 4 GW
    },
    "offwind-ac": {"DE0 0AC": [(0.45, 500.0, 20.0)]},
    "offwind-dc": {
        "DE0 0AC": [(0.55, 1500.0, 60.0)],  # with the AC kind: 52.5% over 2 GW
        "DE0 7AC": [(0.50, 800.0, 90.0)],
    },
}


def _capacity_factor(path: Path, low: float, high: float) -> None:
    span = XS[-1] - XS[0]
    values = low + (high - low) * (XS[None, :] - XS[0]) / span
    grid = xr.DataArray(
        np.broadcast_to(values, (len(YS), len(XS))).astype("float32"),
        coords={"y": YS, "x": XS},
        dims=("y", "x"),
        name="capacity_factor",
    )
    grid.to_netcdf(path)


def _availability(path: Path, buses: list[str]) -> None:
    west = XS < 9.5
    shut = np.isclose(XS, 10.05)
    share = np.zeros((2, len(YS), len(XS)))
    share[0, :, west] = 0.3
    share[1, :, ~west] = 1.0
    share[1, :, shut] = 0.0
    matrix = xr.DataArray(
        share, coords={"bus": buses[:2], "y": YS, "x": XS}, dims=("bus", "y", "x")
    )
    matrix.to_netcdf(path)


def _eligibility(path: Path) -> None:
    to_metres = Transformer.from_crs("EPSG:4326", "EPSG:3035", always_xy=True)
    xs, ys = to_metres.transform([7.0, 12.0, 7.0, 12.0], [53.0, 53.0, 55.3, 55.3])
    x0, x1 = (min(xs) // RES) * RES, (max(xs) // RES + 1) * RES
    y0, y1 = (min(ys) // RES) * RES, (max(ys) // RES + 1) * RES
    nx, ny = int((x1 - x0) / RES), int((y1 - y0) / RES)
    grid = np.full((ny, nx), 255, dtype=np.uint8)
    inner = (slice(ny // 5, 4 * ny // 5), slice(nx // 5, 4 * nx // 5))
    grid[inner] = 0
    grid[ny // 3 : ny // 2, nx // 3 : nx // 2] = 1  # the open block
    grid[ny // 2 : 2 * ny // 3, nx // 2 : 2 * nx // 3] = 2  # the Natura block
    data = xr.Dataset(
        {"eligible": (("y", "x"), grid)},
        coords={
            "x": x0 + RES * (np.arange(nx) + 0.5),
            "y": y1 - RES * (np.arange(ny) + 0.5),
        },
        attrs={"crs": "EPSG:3035", "res": RES},
    )
    data.to_netcdf(path, encoding={"eligible": {"_FillValue": 255}})


def _profile(path: Path, values: dict[str, list[tuple[float, float, float]]]) -> None:
    buses = list(values)
    bins = max(len(v) for v in values.values())
    hours = 24
    # each hour alternates 0.1 above and below the mean, so the mean is exact
    swing = np.where(np.arange(hours) % 2 == 0, 0.1, -0.1)
    profile = np.zeros((1, hours, len(buses), bins))
    p_nom_max = np.zeros((len(buses), bins))
    distance = np.zeros((len(buses), bins))
    for i, bus in enumerate(buses):
        for b, (mean, mw, km) in enumerate(values[bus]):
            profile[0, :, i, b] = mean + swing
            p_nom_max[i, b] = mw
            distance[i, b] = km
    coords = {
        "year": [2020],
        "time": pd.date_range("2013-01-01", periods=hours, freq="h"),
        "bus": buses,
        "bin": list(range(bins)),
    }
    xr.Dataset(
        {
            "profile": (("year", "time", "bus", "bin"), profile),
            "p_nom_max": (("bus", "bin"), p_nom_max),
            "average_distance": (("bus", "bin"), distance),
        },
        coords=coords,
    ).to_netcdf(path)


def _plants(path: Path) -> None:
    frame = pd.DataFrame(
        PLANTS,
        columns=[
            "Name",
            "Fueltype",
            "Technology",
            "Set",
            "Capacity",
            "DateIn",
            "lat",
            "lon",
        ],
    )
    frame["Country"] = "DE"
    frame["DateOut"] = np.nan
    frame["bus"] = "DE0 0AC"
    frame.to_csv(path)


def _base_network(path: Path) -> None:
    buses = pd.DataFrame(BUSES, columns=["name", "x", "y", "v_nom"]).set_index("name")
    lines = pd.DataFrame(
        LINES, columns=["name", "bus0", "bus1", "v_nom", "s_nom", "length", "geometry"]
    ).set_index("name")
    links = pd.DataFrame(
        LINKS, columns=["name", "bus0", "bus1", "p_nom", "geometry"]
    ).set_index("name")
    data: dict[str, tuple[str, np.ndarray]] = {
        "buses_x": ("buses_i", buses["x"].to_numpy()),
        "buses_y": ("buses_i", buses["y"].to_numpy()),
        "buses_v_nom": ("buses_i", buses["v_nom"].to_numpy()),
        "buses_substation_lv": ("buses_i", np.ones(len(buses), dtype=bool)),
        "buses_country": ("buses_i", np.array(["DE"] * len(buses), dtype=object)),
        "lines_bus0": ("lines_i", lines["bus0"].to_numpy(dtype=object)),
        "lines_bus1": ("lines_i", lines["bus1"].to_numpy(dtype=object)),
        "lines_v_nom": ("lines_i", lines["v_nom"].to_numpy()),
        "lines_s_nom": ("lines_i", lines["s_nom"].to_numpy()),
        "lines_length": ("lines_i", lines["length"].to_numpy()),
        "lines_geometry": ("lines_i", lines["geometry"].to_numpy(dtype=object)),
        "links_bus0": ("links_i", links["bus0"].to_numpy(dtype=object)),
        "links_bus1": ("links_i", links["bus1"].to_numpy(dtype=object)),
        "links_p_nom": ("links_i", links["p_nom"].to_numpy()),
        "links_geometry": ("links_i", links["geometry"].to_numpy(dtype=object)),
    }
    dataset = xr.Dataset(
        {k: (dim, v) for k, (dim, v) in data.items()},
        coords={
            "buses_i": buses.index.to_numpy(dtype=object),
            "lines_i": lines.index.to_numpy(dtype=object),
            "links_i": links.index.to_numpy(dtype=object),
        },
    )
    dataset.to_netcdf(path)


def write_demo_run(target: Path) -> Path:
    """Copy the fixture to `target` and add the synthetic inputs under its
    `resources/demo/`; returns `target` (the workdir)."""
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(FIXTURE, target)
    resources = target / "resources" / RUN
    _capacity_factor(resources / "capacity_factor_onwind.nc", 0.2, 0.5)
    _capacity_factor(resources / "capacity_factor_solar.nc", 0.10, 0.13)
    _capacity_factor(resources / "capacity_factor_offwind-ac.nc", 0.4, 0.55)
    _availability(resources / "availability_matrix_onwind.nc", ["DE0 0AC", "DE0 7AC"])
    _availability(resources / "availability_matrix_solar.nc", ["DE0 0AC", "DE0 7AC"])
    _availability(
        resources / "availability_matrix_offwind-ac.nc", ["DE0 0AC", "DE0 7AC"]
    )
    _eligibility(resources / "availability_grid_onwind.nc")
    for tech, values in PROFILES.items():
        _profile(resources / f"profile_{tech}.nc", values)
    _plants(resources / "powerplants.csv")
    (resources / "networks").mkdir(exist_ok=True)
    _base_network(resources / "networks" / "base.nc")
    pd.Series(BUSMAP_SIMPLIFY, name="busmap").rename_axis("name").to_csv(
        resources / "busmap_simplify_network.csv"
    )
    pd.Series(BUSMAP_CLUSTER, name="busmap").rename_axis("name").to_csv(
        resources / "busmap_cluster_network.csv"
    )
    return target
