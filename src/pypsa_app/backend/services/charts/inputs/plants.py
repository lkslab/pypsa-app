"""The existing power plants of a run, from its powerplantmatching list.

`powerplants.csv` (resources) holds every unit pypsa-eur keeps after its
`powerplants_filter`, with a fuel type, a technology, a capacity and a
position. The map groups them by fuel in the app's plant kinds, sizes each
circle by capacity (area in proportion) and cuts by the frame's scale: at
continent scale plants of 100 MW and more, no wind or solar (those are tens of
thousands of small units); closer in smaller units too, with the wind
turbines and solar parks summed per cell of a few km. A window that frames
countries at continent scale (France, Norway, several countries) sums them
on a coarse cell instead of leaving them out.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import numpy as np
import pandas as pd
from pyproj import Transformer

from pypsa_app.backend.schemas.charts import CarrierStyle
from pypsa_app.backend.services.charts.inputs.shapes import COUNTRY_NAMES
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from collections.abc import Collection, Mapping
    from pathlib import Path

    from pypsa_app.backend.services.charts.compilers.polygons import Window

__all__ = [
    "KIND_STYLES",
    "Fleet",
    "PlantGroup",
    "PlantPoint",
    "Survey",
    "cell_km",
    "min_mw",
    "plant_countries",
    "plant_kind",
    "plants",
    "survey",
]


# pypsa-eur's tech_colors for the plant kinds, named as the legend reads them.
KIND_STYLES: Final[dict[str, CarrierStyle]] = {
    "gas": CarrierStyle(color="#e05b09", nice_name="Gas"),
    "coal": CarrierStyle(color="#545454", nice_name="Hard coal"),
    "lignite": CarrierStyle(color="#826837", nice_name="Lignite"),
    "nuclear": CarrierStyle(color="#ff8c00", nice_name="Nuclear"),
    "oil": CarrierStyle(color="#c9c9c9", nice_name="Oil"),
    "hydro": CarrierStyle(color="#298c81", nice_name="Hydro"),
    "PHS": CarrierStyle(color="#51dbcc", nice_name="Pumped hydro"),
    "biomass": CarrierStyle(color="#baa741", nice_name="Biomass"),
    "geothermal": CarrierStyle(color="#ba91b1", nice_name="Geothermal"),
    "battery": CarrierStyle(color="#ace37f", nice_name="Battery"),
    "waste": CarrierStyle(color="#e3d37d", nice_name="Waste"),
    "other": CarrierStyle(color="#8e7cc3", nice_name="Other"),
    "onwind": CarrierStyle(color="#235ebc", nice_name="Onshore wind"),
    "offwind": CarrierStyle(color="#6895dd", nice_name="Offshore wind"),
    "solar": CarrierStyle(color="#f9d002", nice_name="Solar"),
}
_FUELS: Final[dict[str, str]] = {
    "Natural Gas": "gas",
    "Hard Coal": "coal",
    "Lignite": "lignite",
    "Nuclear": "nuclear",
    "Oil": "oil",
    "Hydro": "hydro",
    "Bioenergy": "biomass",
    # the raw powerplantmatching list splits bioenergy by fuel
    "Solid Biomass": "biomass",
    "Biogas": "biomass",
    "Geothermal": "geothermal",
    "Battery": "battery",
    "Waste": "waste",
    "Solar": "solar",
}
# powerplantmatching's country names that differ from the app's.
_COUNTRY_ALIASES: Final = {"GB": "United Kingdom"}
_SUMMED = frozenset({"onwind", "offwind", "solar"})
# Per context zoom: the smallest unit drawn (MW), the cell the wind turbines
# and solar parks are summed on (km, none at the continent), and the circle
# radius r = a + b * sqrt(MW) in px for plants and for the summed cells.
_MIN_MW: Final[dict[int, float]] = {5: 100.0, 7: 50.0, 9: 10.0}
_CELL_KM: Final[dict[int, float | None]] = {5: None, 7: 10.0, 9: 2.0}
# The cell a framed window sums them on at continent scale (km): France in
# about two hundred cells, the whole continent stays without.
_FRAMED_CELL_KM: Final = 30.0
# The smallest summed cell drawn (MW): a country's map keeps the parks and
# wind farms, not every rooftop.
_MIN_CELL_MW: Final[dict[int, float]] = {5: 50.0, 7: 10.0, 9: 0.0}
_PLANT_RADIUS: Final[dict[int, tuple[float, float]]] = {
    5: (0.0, 0.15),
    7: (1.0, 0.3),
    9: (2.2, 0.55),
}
_CELL_RADIUS: Final[dict[int, tuple[float, float]]] = {
    5: (0.4, 0.1),
    7: (0.6, 0.15),
    9: (0.9, 0.22),
}
_SOLAR_SIDE: Final[dict[int, tuple[float, float]]] = {
    5: (1.0, 0.17),
    7: (1.2, 0.2),
    9: (1.8, 0.3),
}
_COLUMNS = ["Name", "Fueltype", "Technology", "Set", "Capacity", "DateIn", "lat", "lon"]
# The dates a `powerplants_filter` reads; a list without one reads it as unknown.
_DATES = ("DateIn", "DateOut")
_EQUAL_AREA = "EPSG:3035"
_MIN_RADIUS = 1.0


@dataclass(frozen=True)
class PlantPoint:
    lon: float
    lat: float
    size: float  # the symbol's size in px (a circle's diameter, a square's side)
    tip: str


@dataclass(frozen=True)
class PlantGroup:
    """One legend entry: a plant kind's points, circles unless `square`."""

    kind: str
    points: list[PlantPoint]
    capacity_mw: float
    square: bool = False
    opacity: float = 0.9


def plant_countries(codes: Collection[str] | None) -> set[str] | None:
    """powerplantmatching's names of the countries `codes`; None for none."""
    if codes is None:
        return None
    return {_COUNTRY_ALIASES.get(c, COUNTRY_NAMES.get(c, c)) for c in codes}


def plant_kind(fueltype: str, technology: str) -> str:
    """The app's plant kind of a powerplantmatching fuel and technology."""
    if fueltype == "Wind":
        return "offwind" if technology == "Offshore" else "onwind"
    if fueltype == "Hydro" and technology == "Pumped Storage":
        return "PHS"
    return _FUELS.get(fueltype, "other")


def _at[T](zoom: int, table: Mapping[int, T]) -> T:
    return table[max((z for z in table if z <= zoom), default=min(table))]


def cell_km(zoom: int, *, framed: bool = False) -> float | None:
    """The cell wind turbines and solar parks are summed on at `zoom`, in km;
    None where they are left out (the continent, unless `framed`: the window
    frames countries)."""
    found = _at(zoom, _CELL_KM)
    return _FRAMED_CELL_KM if found is None and framed else found


def min_mw(zoom: int) -> float:
    """The smallest plant drawn at `zoom`, in MW."""
    return _at(zoom, _MIN_MW)


def _mw(value: float) -> str:
    return f"{value:,.0f} MW" if value >= 10 else f"{value:,.1f} MW"  # noqa: PLR2004


def _read(
    path: Path,
    countries: Collection[str] | None = None,
    query: str | None = None,
) -> tuple[pd.DataFrame, float]:
    """The units of the list with a position and a capacity, of `countries`
    when given, kept by `query` (the workflow's `powerplants_filter`), and
    the MW that query left out."""
    wanted = {*_COLUMNS, "DateOut", "Country"}
    try:
        frame = pd.read_csv(path, usecols=lambda c: c in wanted)
    except ValueError as exc:
        msg = f"{path.name} is not a powerplantmatching list: {exc}"
        raise ChartRenderError(msg) from exc
    missing = [c for c in _COLUMNS if c not in frame.columns and c != "DateIn"]
    if missing:
        msg = f"{path.name} lacks the columns {', '.join(missing)}"
        raise ChartRenderError(msg)
    frame = frame.dropna(subset=["lat", "lon", "Capacity"])
    frame = frame[frame["Capacity"] > 0]
    if countries is not None:
        if "Country" not in frame.columns:
            msg = f"{path.name} names no country per plant"
            raise ChartRenderError(msg)
        frame = frame[frame["Country"].isin(countries)]
    left_out = 0.0
    if query:
        for column in _DATES:
            if column not in frame.columns:
                frame = frame.assign(**{column: np.nan})
        before = float(frame["Capacity"].sum())
        try:
            frame = frame.query(query, engine="python")
        except (KeyError, SyntaxError, TypeError, ValueError) as exc:
            msg = f"the workflow's powerplants_filter does not apply: {exc}"
            raise ChartRenderError(msg) from exc
        left_out = before - float(frame["Capacity"].sum())
    frame = frame.copy()
    frame["kind"] = [
        plant_kind(str(f), str(t))
        for f, t in zip(frame["Fueltype"], frame["Technology"], strict=True)
    ]
    return frame, left_out


def _inside(frame: pd.DataFrame, window: Window) -> pd.Series:
    return (
        (frame["lon"] >= window.west)
        & (frame["lon"] <= window.east)
        & (frame["lat"] >= window.south)
        & (frame["lat"] <= window.north)
    )


def _plant_points(part: pd.DataFrame, zoom: int) -> list[PlantPoint]:
    a, b = _PLANT_RADIUS[max(z for z in _PLANT_RADIUS if z <= zoom)]
    points: list[PlantPoint] = []
    for row in part.sort_values("Capacity", ascending=False).itertuples(index=False):
        capacity = float(row.Capacity)
        radius = max(a + b * math.sqrt(capacity), _MIN_RADIUS)
        year = ""
        if "DateIn" in part.columns and pd.notna(row.DateIn):
            year = f", {int(row.DateIn)}"
        kind = KIND_STYLES[str(row.kind)].nice_name
        tip = f"{row.Name}: {kind}, {_mw(capacity)}{year}"
        points.append(
            PlantPoint(
                round(float(row.lon), 4),
                round(float(row.lat), 4),
                round(2 * radius, 2),
                tip,
            )
        )
    return points


def _summed_points(
    part: pd.DataFrame, kind: str, zoom: int, cell_km: float
) -> list[PlantPoint]:
    to_metres = Transformer.from_crs("EPSG:4326", _EQUAL_AREA, always_xy=True)
    mx, my = to_metres.transform(part["lon"].to_numpy(), part["lat"].to_numpy())
    size = cell_km * 1000.0
    cells = pd.DataFrame(
        {
            "cx": np.floor(np.asarray(mx) / size),
            "cy": np.floor(np.asarray(my) / size),
            "mw": part["Capacity"].to_numpy(dtype=float),
            "lon": part["lon"].to_numpy(dtype=float),
            "lat": part["lat"].to_numpy(dtype=float),
        }
    )
    cells["wlon"] = cells["lon"] * cells["mw"]
    cells["wlat"] = cells["lat"] * cells["mw"]
    summed = cells.groupby(["cx", "cy"]).agg(
        mw=("mw", "sum"), n=("mw", "size"), wlon=("wlon", "sum"), wlat=("wlat", "sum")
    )
    square = kind == "solar"
    a, b = _at(zoom, _SOLAR_SIDE if square else _CELL_RADIUS)
    unit = "parks" if square else "turbines"
    name = KIND_STYLES[kind].nice_name
    floor = _at(zoom, _MIN_CELL_MW)
    points: list[PlantPoint] = []
    for row in summed.sort_values("mw", ascending=False).itertuples():
        mw = float(row.mw)
        if mw < floor:
            continue
        extent = a + b * math.sqrt(mw)
        size_px = extent if square else 2 * extent
        tip = f"{name}, {_mw(mw)} in {int(row.n)} {unit} within {cell_km:g} km"
        points.append(
            PlantPoint(
                round(row.wlon / mw, 4), round(row.wlat / mw, 4), round(size_px, 2), tip
            )
        )
    return points


@dataclass(frozen=True)
class Survey:
    """The plants a map draws, and the MW the workflow's filter left out
    (retired, not yet built)."""

    groups: list[PlantGroup]
    left_out_mw: float


@dataclass(frozen=True)
class Fleet:
    """Every unit by kind, `(kind, MW, units)`, largest first, and the MW the
    workflow's filter left out."""

    kinds: list[tuple[str, float, int]]
    left_out_mw: float


def plants(
    path: Path, window: Window, zoom: int, countries: Collection[str] | None = None
) -> list[PlantGroup]:
    """The plant groups to draw, in drawing order (the summed cells first,
    then the plants by kind, each group its largest first so small ones draw
    on top); `countries` (powerplantmatching's country names) keeps only
    their plants."""
    return survey(path, window, zoom, countries).groups


def survey(
    path: Path,
    window: Window,
    zoom: int,
    countries: Collection[str] | None = None,
    query: str | None = None,
    *,
    framed: bool = False,
) -> Survey:
    """The plant groups `plants` draws; `query` is the workflow's
    `powerplants_filter`, `framed` says the window frames countries (see
    `cell_km`)."""
    frame, left_out = _read(path, countries, query)
    drawn = frame[_inside(frame, window)]
    if drawn.empty:
        msg = "no plant of the list lies inside the window"
        raise ChartRenderError(msg)
    return Survey(_groups(drawn, zoom, framed=framed), left_out)


def fleet(
    path: Path,
    window: Window,
    countries: Collection[str] | None = None,
    query: str | None = None,
) -> Fleet:
    """The capacity by kind of `countries` wherever their units stand
    (offshore farms past the land too), else of the window; `query` is the
    workflow's `powerplants_filter`."""
    frame, left_out = _read(path, countries, query)
    if countries is None:
        frame = frame[_inside(frame, window)]
    if frame.empty:
        msg = "no plant of the list stands in these countries"
        raise ChartRenderError(msg)
    totals = frame.groupby("kind")["Capacity"].agg(["sum", "size"])
    totals = totals.sort_values("sum", ascending=False)
    kinds = [
        (str(kind), round(float(row["sum"]), 1), int(row["size"]))
        for kind, row in totals.iterrows()
    ]
    return Fleet(kinds, left_out)


def _groups(frame: pd.DataFrame, zoom: int, *, framed: bool) -> list[PlantGroup]:
    floor = min_mw(zoom)
    cell = cell_km(zoom, framed=framed)
    groups: list[PlantGroup] = []
    summed = frame[frame["kind"].isin(_SUMMED)]
    if cell is not None and not summed.empty:
        for kind in ("solar", "offwind", "onwind"):
            part = summed[summed["kind"] == kind]
            if part.empty:
                continue
            groups.append(
                PlantGroup(
                    kind,
                    _summed_points(part, kind, zoom, cell),
                    round(float(part["Capacity"].sum()), 1),
                    square=kind == "solar",
                    opacity=1.0 if kind == "solar" else 0.85,
                )
            )
    big = frame[~frame["kind"].isin(_SUMMED) & (frame["Capacity"] >= floor)]
    totals = big.groupby("kind")["Capacity"].sum().sort_values()
    for kind in totals.index:  # the smallest fleet first: the largest draws on top
        part = big[big["kind"] == kind]
        groups.append(
            PlantGroup(
                str(kind), _plant_points(part, zoom), round(float(totals[kind]), 1)
            )
        )
    if not groups:
        msg = f"no plant of {_mw(floor)} or more lies inside the window"
        raise ChartRenderError(msg)
    return groups
