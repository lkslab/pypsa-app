"""A synthetic dataset store for the store-backed input maps, written under
the installed data dir: the pinned fork's files and one version of each kept
dataset, every file made on demand (no binary fixtures).

Checkable by design: the land cover is arable everywhere except an urban
block around Kiel, an industrial one around Hamburg, a forest east of Kiel, a
lake west of Hamburg and the sea along the northern edge; the plant list is
the demo run's plants in Germany plus two in Denmark; the prebuilt grid has a
German 380 kV line with its own WKT, a German 220 kV line without one (the
straight segment then), a German-Danish 400 kV line, a Danish-only line and a
DC link to Sweden, its lengths in metres; the capacity factor per cell rises
from west to east onshore and is flat at sea; the NUTS3 regions are boxes,
four in Germany (Hamburg the densest, one without a figure), two in Denmark
and one in Sweden. The district heating areas are two boxes in Germany (the
Hamburg one the denser) and one in Denmark; the rock under Germany warms by
30 °C a km and from east to west (the Rhine side the hottest); the energy
balances and the emission history hold Germany and France (Great Britain's
emissions stop in 2018, as the EEA's newer releases have no UK).
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely
import xarray as xr
from pyproj import Transformer

from tests.helpers.datasets import (
    BALANCE_VERSION,
    COSTS_VERSION,
    DH_VERSION,
    EMISSION_VERSION,
    INDUSTRY_HEAT_VERSION,
    INDUSTRY_VERSION,
    NUTS3_VERSION,
    TEMPERATURE_VERSION,
    seed_pinned,
    write_dataset,
)
from tests.helpers.rundata import PLANTS, XS, YS

__all__ = [
    "BALANCE_ROWS",
    "COST_ROWS",
    "CUTOUT",
    "DH_AREAS",
    "DK_PLANTS",
    "FOREST_AT",
    "KIEL",
    "LAKE_AT",
    "NUTS3_REGIONS",
    "write_demo_store",
]

CUTOUT = "europe-2013-sarah3-era5"
# CORINE grid codes: 1 continuous urban, 3 industrial or commercial, 12 arable,
# 24 coniferous forest, 41 water bodies, 44 sea and ocean.
URBAN, INDUSTRIAL, ARABLE, FOREST, LAKE, SEA = 1, 3, 12, 24, 41, 44
KIEL = (10.13, 54.32)
HAMBURG = (9.99, 53.55)
FOREST_AT = (11.2, 54.0)
LAKE_AT = (8.9, 53.6)
DK_PLANTS = [
    ("Esbjerg", "Hard Coal", "Steam Turbine", "CHP", 400.0, 1992, 55.47, 8.45),
    ("Aabenraa", "Natural Gas", "CCGT", "PP", 300.0, 2000, 55.04, 9.42),
    # far out in the North Sea, past the frame of Denmark's land
    ("Far out", "Wind", "Offshore", "PP", 1000.0, 2020, 56.6, 3.0),
    # the pinned powerplants_filter leaves out a plant not yet in service
    ("Next year", "Natural Gas", "CCGT", "PP", 800.0, 2030, 55.70, 12.50),
]
NUTS3_REGIONS = [
    # id, name, country, people (None: no figure), box west south east north
    ("DE600", "Hamburg", "DE", 1_850_000, (9.75, 53.40, 10.30, 53.75)),
    ("DEF02", "Kiel", "DE", 247_000, (10.00, 54.25, 10.30, 54.45)),
    ("DEF0C", "Schleswig-Flensburg", "DE", 200_000, (9.00, 54.45, 10.00, 54.85)),
    ("DEF0X", "Nowhere", "DE", None, (8.60, 54.00, 9.00, 54.40)),
    ("DK032", "Sydjylland", "DK", 730_000, (8.20, 54.90, 9.80, 55.70)),
    ("DK011", "Byen Kobenhavn", "DK", 1_850_000, (12.40, 55.60, 12.70, 55.75)),
    ("SE224", "Skane", "SE", 1_400_000, (13.00, 55.35, 14.50, 56.10)),
]
_GRID_BUSES = [
    # bus_id, voltage, x, y, country
    ("b1", 380, 8.9, 54.6, "DE"),
    ("b2", 380, 9.6, 54.3, "DE"),
    ("b3", 220, 10.1, 54.4, "DE"),
    ("b4", 400, 9.4, 55.0, "DK"),
    ("b5", 400, 10.0, 55.2, "DK"),
    ("b6", 400, 11.9, 55.3, "SE"),
]


def _wkt(*points: tuple[float, float]) -> str:
    return "'LINESTRING (" + ", ".join(f"{x} {y}" for x, y in points) + ")'"


def _corine(path: Path) -> None:
    import rasterio
    from rasterio.crs import CRS
    from rasterio.transform import from_origin

    to_metres = Transformer.from_crs("EPSG:4326", "EPSG:3035", always_xy=True)
    xs, ys = to_metres.transform([6.5, 12.5, 6.5, 12.5], [52.8, 52.8, 55.8, 55.8])
    res = 1000.0
    left, top = min(xs) - res, max(ys) + res
    width = int((max(xs) - left) / res) + 2
    height = int((top - min(ys)) / res) + 2
    data = np.full((height, width), ARABLE, dtype=np.uint8)
    data[:, :4] = 255  # nodata at the western edge, as outside CORINE's cover
    data[:3, 4:] = SEA  # the sea along the northern edge
    for (lon, lat), code in (
        (KIEL, URBAN),
        (HAMBURG, INDUSTRIAL),
        (FOREST_AT, FOREST),
        (LAKE_AT, LAKE),
    ):
        mx, my = to_metres.transform(lon, lat)
        col, row = int((mx - left) / res), int((top - my) / res)
        data[row - 8 : row + 8, col - 8 : col + 8] = code
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=1,
        dtype="uint8",
        # as the real file: a local CS naming the projection, no EPSG code
        crs=CRS.from_wkt(
            'LOCAL_CS["Projection Name = ETRS_1989_LAEA",UNIT["metre",1],'
            'AXIS["Easting",EAST],AXIS["Northing",NORTH]]'
        ),
        transform=from_origin(left, top, res, res),
        nodata=255,
    ) as dst:
        dst.write(data, 1)


def _plants() -> str:
    rows = [(*p, "Germany") for p in PLANTS] + [(*p, "Denmark") for p in DK_PLANTS]
    frame = pd.DataFrame(
        rows,
        columns=[
            "Name", "Fueltype", "Technology", "Set", "Capacity", "DateIn",
            "lat", "lon", "Country",
        ],
    )  # fmt: skip
    return frame.to_csv(index_label="id")


def _grid() -> dict[str, str]:
    buses = ["bus_id,voltage,dc,symbol,under_construction,tags,x,y,country,geometry"]
    buses += [
        f"{b},{v},f,Substation,f,way/{i},{x},{y},{c},'POINT ({x} {y})'"
        for i, (b, v, x, y, c) in enumerate(_GRID_BUSES)
    ]
    header = (
        "line_id,bus0,bus1,voltage,i_nom,circuits,s_nom,r,x,b,length,"
        "underground,under_construction,type,tags,geometry"
    )
    lines = [
        header,
        (
            f"l1,b1,b2,380,2.58,1,1700.0,1,1,0,62000.0,f,f,t,way/1,"
            f"{_wkt((8.9, 54.6), (9.2, 54.5), (9.6, 54.3))}"
        ),
        "l2,b2,b3,220,1.29,1,500.0,1,1,0,40000.0,f,f,t,way/2,",
        (
            f"l3,b2,b4,400,2.58,1,1800.0,1,1,0,80000.0,f,f,t,way/3,"
            f"{_wkt((9.6, 54.3), (9.4, 55.0))}"
        ),
        (
            f"l4,b4,b5,400,2.58,1,1800.0,1,1,0,45000.0,f,f,t,way/4,"
            f"{_wkt((9.4, 55.0), (10.0, 55.2))}"
        ),
    ]
    links = [
        "link_id,bus0,bus1,voltage,p_nom,length,underground,under_construction,tags,geometry",
        f"k1,b3,b6,450,600,250000.0,t,f,relation/9,{_wkt((10.1, 54.4), (11.9, 55.3))}",
    ]
    return {
        "buses.csv": "\n".join(buses) + "\n",
        "lines.csv": "\n".join(lines) + "\n",
        "links.csv": "\n".join(links) + "\n",
        "converters.csv": "converter_id,bus0,bus1,voltage,p_nom,geometry\n",
        "transformers.csv": (
            "transformer_id,bus0,bus1,voltage_bus0,voltage_bus1,s_nom,geometry\n"
        ),
    }


def _cell_cf(tech: str, folder: Path) -> Path:
    lon, _lat = np.meshgrid(XS, YS)
    if tech.startswith("offwind"):
        values = np.full(lon.shape, 0.42)
    elif tech.startswith("solar"):
        values = 0.10 + 0.002 * (lon - XS[0])
    else:
        values = 0.18 + 0.03 * (lon - XS[0])
    path = folder / f"capacity_factor_{tech}.nc"
    xr.DataArray(
        values.astype("float32"),
        coords={"y": YS, "x": XS},
        dims=("y", "x"),
        name="capacity_factor",
    ).to_netcdf(path)
    return path


def _nuts3() -> bytes:
    boxes = [shapely.box(*box) for *_, box in NUTS3_REGIONS]
    frame = gpd.GeoDataFrame(
        {
            "id": [r[0] for r in NUTS3_REGIONS],
            "name": [r[1] for r in NUTS3_REGIONS],
            "country": [r[2] for r in NUTS3_REGIONS],
            "pop": [r[3] for r in NUTS3_REGIONS],
            "gdp": [40_000.0] * len(NUTS3_REGIONS),
        },
        geometry=boxes,
        crs="EPSG:4326",
    )
    frame["area_km2"] = frame.geometry.to_crs("EPSG:3035").area / 1e6
    return frame.to_json().encode()


# The industrial sites: two German works, a Danish refinery, a Norwegian field
# at sea and a Welsh steelworks from the NAEI; the left-out table sums what the
# build dropped per country.
_SITE_COLUMNS = (
    "site_id,name,country,lat,lon,sector,activity,nace,co2_t,year,source,location"
)
_SITE_ROWS = (
    ("DE_1", "Hüttenwerk Salzgitter", "DE", 52.16, 10.40, "Iron and steel", 6e6),
    ("DE_2", "Zementwerk Lägerdorf", "DE", 53.88, 9.58, "Cement and lime", 1e6),
    ("DE_3", "Bäckerei Hamburg", "DE", 53.55, 10.00, "Food and drink", 3e4),
    ("DK_1", "Kalundborg Refinery", "DK", 55.67, 11.09, "Refining", 5e5),
    ("NO_1", "Equinor Energy Osebergfeltet", "NO", 60.53, 2.80,
     "Oil and gas extraction", 9.75e5),
    ("GB_NAEI_1", "Tata Steel Port Talbot", "GB", 51.57, -3.77, "Iron and steel", 4e6),
)  # fmt: skip
INDUSTRIAL_SITES = "\n".join(
    [
        _SITE_COLUMNS,
        *(
            f"{i},{name},{c},{lat},{lon},{sector},,,{t:.0f},"
            + ("2024,uk_naei,reported" if c == "GB" else "2025,eu_ets,address")
            for i, name, c, lat, lon, sector, t in _SITE_ROWS
        ),
    ]
)
INDUSTRIAL_LEFT_OUT = """\
country,reason,sites,co2_t
DE,power and heat,2,9000000
DE,unclassified combustion,1,200000
"""


# District heating areas: (id, country, demand GWh, box).
DH_AREAS = (
    (1, "DE", 4000.0, (9.9, 53.5, 10.1, 53.6)),
    (2, "DE", 300.0, (10.0, 54.25, 10.2, 54.35)),
    (3, "DK", 2500.0, (12.4, 55.6, 12.7, 55.75)),
)
DH_SHARES = """\
country,share to satisfy heat demand (residential) in percent,capacity[MWth]
DE,14,49000
DK,64,26000
"""


def _dh_areas() -> bytes:
    frame = gpd.GeoDataFrame(
        {
            "area_id": [a[0] for a in DH_AREAS],
            "country": [a[1] for a in DH_AREAS],
            "demand_gwh": [a[2] for a in DH_AREAS],
        },
        geometry=[shapely.box(*a[3]) for a in DH_AREAS],
        crs="EPSG:4326",
    )
    frame["area_km2"] = frame.geometry.to_crs("EPSG:3035").area / 1e6
    frame["density"] = frame["demand_gwh"] / frame["area_km2"]
    return frame.to_json().encode()


def _temperature(folder: Path) -> Path:
    lons = np.round(np.arange(5.0, 15.05, 0.1), 3)
    lats = np.round(np.arange(47.0, 55.05, 0.1), 3)
    lon, _lat = np.meshgrid(lons, lats)
    depths = [2, 3, 5]
    values = np.stack([20 + 30 * d + 3 * (15 - lon) for d in depths])
    path = folder / "geothermal_temperature.nc"
    xr.DataArray(
        values.astype("float32"),
        coords={"depth_km": depths, "lat": lats, "lon": lons},
        dims=("depth_km", "lat", "lon"),
        name="temperature",
    ).to_dataset().to_netcdf(path)
    return path


# Final energy use, TWh: (country, sector, carrier, 2023, 2024).
BALANCE_ROWS = (
    ("DE", "Industry", "Electricity", 200.0, 190.0),
    ("DE", "Industry", "Natural gas", 220.0, 210.0),
    ("DE", "Households", "Natural gas", 250.0, 240.0),
    ("DE", "Households", "Electricity", 130.0, 128.0),
    ("DE", "Households", "Heat", 50.0, 52.0),
    ("DE", "Road transport", "Oil", 560.0, 550.0),
    ("FR", "Industry", "Electricity", 110.0, 112.0),
    ("FR", "Households", "Electricity", 150.0, 155.0),
    ("FR", "Road transport", "Oil", 450.0, 440.0),
)


def _balances() -> bytes:
    rows = [
        (c, year, sector, carrier, twh)
        for c, sector, carrier, *values in BALANCE_ROWS
        for year, twh in zip((2023, 2024), values, strict=True)
    ]
    frame = pd.DataFrame(rows, columns=["country", "year", "sector", "carrier", "twh"])
    return frame.to_csv(index=False).encode()


# country, sector, band, TWh a year
INDUSTRY_HEAT_ROWS = (
    ("DE", "Chemicals", "heat<100", 20.0),
    ("DE", "Chemicals", "heat100-200", 60.0),
    ("DE", "Chemicals", "heat200-500", 15.0),
    ("DE", "Cement and lime", "heat500+", 30.0),
    ("DE", "Food and drink", "heat<100", 10.0),
    ("DE", "Food and drink", "heat100-200", 25.0),
    ("FR", "Chemicals", "heat100-200", 30.0),
    ("FR", "Cement and lime", "heat500+", 12.0),
)


def _industry_heat() -> bytes:
    frame = pd.DataFrame(
        INDUSTRY_HEAT_ROWS, columns=["country", "sector", "band", "twh"]
    )
    return frame.to_csv(index=False).encode()


def _emissions() -> bytes:
    rows = []
    for country, scale, last in (
        ("DE", 1.0, 2024),
        ("FR", 0.4, 2024),
        ("GB", 0.6, 2018),
    ):
        for year in range(1990, last + 1):
            fall = 1 - 0.015 * (year - 1990)
            for gas, share in (("ghg", 1.0), ("co2", 0.85)):
                for sector, mt in (
                    ("Energy industries", 400.0),
                    ("Transport", 160.0),
                    ("Agriculture", 70.0),
                ):
                    rows.append((country, year, gas, sector, mt * scale * fall * share))
                lulucf = 20.0 if country == "DE" else -30.0
                rows.append((country, year, gas, "LULUCF", lulucf * scale))
                rows.append((country, year, gas, "International aviation", 30 * scale))
    frame = pd.DataFrame(rows, columns=["country", "year", "gas", "sector", "mt"])
    return frame.to_csv(index=False).encode()


# technology-data rows (v0.15.0, 2030) the technology cost chart reads: the
# four heating technologies, the hydrogen pair, two of wind and solar, the
# industry steam and direct firing rows, two gas plants, the fuel rows, and the
# units the chart converts or refuses. The 2050 table halves the heat pump's investment.
_DEA = "Danish Energy Agency, inputs/technologydata_heating_2018.xlsx"
_OLD = " from old pypsa cost assumptions"
_BOILER = "decentral gas boiler"
_PUMP = "decentral air-sourced heat pump"
_HEATER = "decentral resistive heater"
_SOLAR = "decentral solar thermal"
_SCHABER = "Schaber thesis"
_STEAM = "Danish Energy Agency, inputs/technology_data_for_industrial_process_heat.xlsx"
# (investment EUR/kW, FOM %/year, VOM EUR/MWh, efficiency)
_INDUSTRY_HEAT = {
    "gas boiler steam": (57.5516, 4.18, 1.2661, 0.93),
    "electric boiler steam": (88.6295, 1.4571, 1.1079, 0.99),
    "industrial heat pump high temperature": (1183.28, 0.0931, 4.0516, 3.05),
    "solid biomass boiler steam": (748.1712, 6.0754, 3.5768, 0.89),
    "direct firing gas": (18.992, 1.1818, 0.3514, 1.0),
    "direct firing solid fuels": (278.5499, 1.5, 0.4182, 1.0),
}
COST_ROWS: tuple[tuple[str, str, float, str, str, str], ...] = (
    (_BOILER, "investment", 396.4958, "EUR/kW_th", _DEA, "202 gas boiler"),
    (_BOILER, "FOM", 6.6924, "%/year", _DEA, ""),
    (_BOILER, "efficiency", 0.98, "per unit", _DEA, ""),
    (_BOILER, "lifetime", 20.0, "years", _DEA, ""),
    (_BOILER, "discount rate", 0.04, "per unit", "Palzer thesis", _OLD),
    (_PUMP, "investment", 1135.4326, "EUR/kW_th", _DEA, "207.3 Air to water"),
    (_PUMP, "FOM", 3.0014, "%/year", _DEA, ""),
    (_PUMP, "efficiency", 3.6, "per unit", _DEA, ""),
    (_HEATER, "investment", 133.5803, "EUR/kWhth", _SCHABER, _OLD),
    (_HEATER, "FOM", 2.0, "%/year", _SCHABER, _OLD),
    (_HEATER, "efficiency", 0.9, "per unit", _SCHABER, _OLD),
    (_SOLAR, "investment", 360666.8395, "EUR/1000m2", "HP", _OLD),
    (_SOLAR, "FOM", 1.3, "%/year", "HP", _OLD),
    ("SMR", "investment", 659179.2942, "EUR/MW_CH4", "Danish Energy Agency", ""),
    ("SMR", "FOM", 5.0, "%/year", "Danish Energy Agency", ""),
    ("SMR", "efficiency", 0.76, "per unit (in LHV)", "Danish Energy Agency", ""),
    ("electrolysis", "investment", 1886.0019, "EUR/kW_e", "private communications", ""),
    ("electrolysis", "FOM", 4.0, "%/year", "private communications", ""),
    ("electrolysis", "efficiency", 0.6217, "per unit", "private communications", ""),
    ("onwind", "investment", 1383.3059, "EUR/kW", "Danish Energy Agency", ""),
    ("onwind", "FOM", 1.2167, "%/year", "Danish Energy Agency", ""),
    ("onwind", "VOM", 1.8033, "EUR/MWh", "Danish Energy Agency", ""),
    ("solar-utility", "investment", 482.4785, "EUR/kW_e", "Danish Energy Agency", ""),
    ("solar-utility", "FOM", 2.4757, "%/year", "Danish Energy Agency", ""),
    *(
        (tech, param, value, unit, _STEAM, "")
        for tech, values in _INDUSTRY_HEAT.items()
        for param, value, unit in zip(
            ("investment", "FOM", "VOM", "efficiency"),
            values,
            ("EUR/kW", "%/year", "EUR/MWh", "per unit"),
            strict=True,
        )
    ),
    ("CCGT", "investment", 1108.7166, "EUR/kW", "Danish Energy Agency", ""),
    ("CCGT", "efficiency", 0.58, "per unit", "Danish Energy Agency", ""),
    ("OCGT", "investment", 581.3949, "EUR/kW", "Danish Energy Agency", ""),
    ("OCGT", "efficiency", 0.41, "per unit", "Danish Energy Agency", ""),
    ("gas", "fuel", 28.4158, "EUR/MWh_th", "World Bank (2025) Commodity Markets", ""),
    ("gas", "CO2 intensity", 0.198, "tCO2/MWh_th", "Stoichiometric calculation", ""),
)
_COST_COLUMNS = ["technology", "parameter", "value", "unit", "source"]


def _costs(year: int) -> bytes:
    rows = [
        (t, p, v / 2 if (t, p, year) == (_PUMP, "investment", 2050) else v, u, s, d)
        for t, p, v, u, s, d in COST_ROWS
    ]
    frame = pd.DataFrame(rows, columns=[*_COST_COLUMNS, "further description"])
    frame["currency_year"] = 2020
    return frame.to_csv(index=False).encode()


def write_demo_store() -> None:
    """Seed the pinned files and write one version of every kept dataset."""
    seed_pinned()
    with tempfile.TemporaryDirectory() as scratch:
        folder = Path(scratch)
        _corine(folder / "corine.tif")
        write_dataset(
            "corine", "v18_5", {"corine.tif": (folder / "corine.tif").read_bytes()}
        )
        techs = ("onwind", "offwind-ac", "offwind-dc", "offwind-float", "solar")
        paths = [_cell_cf(t, folder) for t in (*techs, "solar-hsat")]
        cf = {p.name: p.read_bytes() for p in paths}
        write_dataset("cell_capacity_factor", CUTOUT, cf, origin="backend:z3")
        write_dataset(
            "geothermal_temperature",
            TEMPERATURE_VERSION,
            {"geothermal_temperature.nc": _temperature(folder).read_bytes()},
            origin="backend:z3",
        )
    write_dataset("powerplants", "0.8.1", {"powerplants.csv": _plants().encode()})
    write_dataset("osm", "0.7", {k: v.encode() for k, v in _grid().items()})
    write_dataset(
        "nuts3_population",
        NUTS3_VERSION,
        {"nuts3_population.geojson": _nuts3()},
        origin="backend:z3",
    )
    write_dataset(
        "industrial_sites",
        INDUSTRY_VERSION,
        {
            "industrial_sites.csv": INDUSTRIAL_SITES.encode(),
            "industrial_sites_left_out.csv": INDUSTRIAL_LEFT_OUT.encode(),
        },
        origin="backend:z3",
    )
    write_dataset(
        "dh_areas_map",
        DH_VERSION,
        {
            "dh_areas.geojson": _dh_areas(),
            "district_heat_share.csv": DH_SHARES.encode(),
        },
        origin="backend:z3",
    )
    write_dataset(
        "energy_balance_summary",
        BALANCE_VERSION,
        {"energy_balance_summary.csv": _balances()},
        origin="backend:z3",
    )
    write_dataset(
        "emission_history",
        EMISSION_VERSION,
        {"emission_history.csv": _emissions()},
        origin="backend:z3",
    )
    write_dataset(
        "industry_heat_demand",
        INDUSTRY_HEAT_VERSION,
        {"industry_heat_demand.csv": _industry_heat()},
        origin="backend:z3",
    )
    write_dataset(
        "costs",
        COSTS_VERSION,
        {f"costs_{year}.csv": _costs(year) for year in range(2020, 2051, 5)},
    )
