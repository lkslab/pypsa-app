"""The grid a run starts from: the lines, DC links and substations of its
base network, and the model bus each substation folds into.

`networks/base.nc` is pypsa-eur's OSM-based base network; this reads only its
static tables (never the snapshots), takes each line's own geometry where the
file has one and the straight bus-to-bus segment otherwise, and clips and
simplifies to the window. Lines are grouped by voltage (380 and 220 kV) with a
width by capacity; links are the DC links. The two busmaps (base to
simplified, simplified to clustered) chain a substation to its model bus, so
at region scale the substations are coloured by the bus they become.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from itertools import pairwise
from typing import TYPE_CHECKING, Any, Final

import numpy as np
import pandas as pd
import shapely
import xarray as xr

from pypsa_app.backend.services.charts.inputs.netcdf import NETCDF_LOCK
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from collections.abc import Collection
    from pathlib import Path

    from pypsa_app.backend.services.charts.compilers.polygons import Window
    from pypsa_app.backend.services.charts.inputs.files import LayerFiles, StoreFiles

__all__ = ["GridLine", "GridLines", "Substations", "existing_grid", "grid"]

_HIGH_KV = 300.0
# The artifact's width rule at region scale: 1.2 px + MVA / 1698 (one 380 kV
# circuit); the continent scales it down.
_WIDTH_BASE = 1.2
_WIDTH_PER_MVA = 1 / 1698
_DC_WIDTH = 2.0
_SUBSTATION_SIZE = 5.8  # px diameter
# A link shorter than this (km) is a converter stub between two buses of one
# station, not a DC link.
_MIN_LINK_KM = 2.0
_WEIGHT_AT: Final[dict[int, float]] = {5: 0.45, 7: 0.7, 9: 1.0}
_SUBSTATIONS_AT_ZOOM = 9
_PIXELS = 704 * 2
_DECIMALS = 4
_EQUAL_AREA = "EPSG:3035"


@dataclass(frozen=True)
class GridLine:
    coords: list[list[float]]
    width: float
    tip: str


@dataclass(frozen=True)
class GridLines:
    """One stroke role (`ac380`, `ac220`, `dc`) and its lines."""

    role: str
    lines: list[GridLine]
    dashed: bool = False
    circuits: int = 0
    km: float = 0.0
    capacity: float = 0.0  # MVA or MW


@dataclass(frozen=True)
class Substations:
    """The substations by the model bus they fold into (`""` when unknown):
    `(lon, lat, tip)` each."""

    by_bus: dict[str, list[tuple[float, float, str]]]


def _table(ds: xr.Dataset, component: str, columns: list[str]) -> pd.DataFrame:
    dim = f"{component}_i"
    if dim not in ds.dims:
        return pd.DataFrame(columns=columns)
    data = {}
    for column in columns:
        name = f"{component}_{column}"
        if name in ds:
            data[column] = ds[name].to_numpy()
    index = ds[dim].to_numpy().astype(str)
    return pd.DataFrame(data, index=index)


def _geometries(frame: pd.DataFrame, buses: pd.DataFrame) -> np.ndarray:
    """Each branch's own geometry, or the straight segment between its buses."""
    out = np.empty(len(frame), dtype=object)
    wkt = frame["geometry"].astype(str) if "geometry" in frame.columns else None
    for i, (bus0, bus1) in enumerate(
        zip(frame["bus0"].astype(str), frame["bus1"].astype(str), strict=True)
    ):
        geometry = None
        if wkt is not None:
            # pandas keeps a missing geometry NaN through astype(str)
            raw = wkt.iloc[i]
            text = raw.strip() if isinstance(raw, str) else ""
            if text.startswith(("LINESTRING", "MULTILINESTRING")):
                try:
                    geometry = shapely.from_wkt(text)
                except shapely.errors.GEOSException:
                    geometry = None
        if geometry is None and bus0 in buses.index and bus1 in buses.index:
            geometry = shapely.linestrings(
                [
                    [float(buses.loc[bus0, "x"]), float(buses.loc[bus0, "y"])],
                    [float(buses.loc[bus1, "x"]), float(buses.loc[bus1, "y"])],
                ]
            )
        out[i] = geometry
    return out


def _fit(geometries: np.ndarray, window: Window) -> list[Any]:
    tolerance = round(window.width / _PIXELS, 5)
    present = np.array([g is not None for g in geometries])
    fitted: list[Any] = [None] * len(geometries)
    if not present.any():
        return fitted
    clipped = shapely.clip_by_rect(
        geometries[present], window.west, window.south, window.east, window.north
    )
    simplified = shapely.simplify(clipped, tolerance, preserve_topology=False)
    rounded = shapely.set_precision(simplified, 10**-_DECIMALS, mode="pointwise")
    for i, g in zip(np.flatnonzero(present), rounded, strict=True):
        fitted[i] = None if g is None or g.is_empty else g
    return fitted


def _polylines(geometry: Any) -> list[list[list[float]]]:
    parts = (
        shapely.get_parts(geometry)
        if geometry.geom_type != "LineString"
        else [geometry]
    )
    return [
        [
            [round(float(x), _DECIMALS), round(float(y), _DECIMALS)]
            for x, y in part.coords
        ]
        for part in parts
        if part.geom_type == "LineString" and len(part.coords) >= 2  # noqa: PLR2004
    ]


def _km(geometry: Any) -> float:
    """A rough length of a lon/lat line in km (haversine along its vertices)."""
    total = 0.0
    for part in (
        shapely.get_parts(geometry)
        if geometry.geom_type != "LineString"
        else [geometry]
    ):
        coords = list(part.coords)
        for (x0, y0), (x1, y1) in pairwise(coords):
            phi0, phi1 = math.radians(y0), math.radians(y1)
            d_phi, d_lambda = phi1 - phi0, math.radians(x1 - x0)
            a = (
                math.sin(d_phi / 2) ** 2
                + math.cos(phi0) * math.cos(phi1) * math.sin(d_lambda / 2) ** 2
            )
            total += 2 * 6371.0 * math.asin(math.sqrt(a))
    return total


def _weight(zoom: int) -> float:
    return _WEIGHT_AT[max((z for z in _WEIGHT_AT if z <= zoom), default=5)]


def _model_bus(files: LayerFiles) -> pd.Series | None:
    simplify = files.extra.get("busmap_simplify")
    cluster = files.extra.get("busmap_cluster")
    if simplify is None or cluster is None:
        return None
    first = pd.read_csv(simplify, index_col=0).iloc[:, 0].astype(str)
    second = pd.read_csv(cluster, index_col=0).iloc[:, 0].astype(str)
    chained = first.map(second)
    chained.index = chained.index.astype(str)
    return chained


def _read_tables(path: Path) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    try:
        with NETCDF_LOCK, xr.open_dataset(path) as ds:
            buses = _table(ds, "buses", ["x", "y", "v_nom", "substation_lv", "country"])
            lines = _table(
                ds,
                "lines",
                [
                    "bus0",
                    "bus1",
                    "v_nom",
                    "s_nom",
                    "num_parallel",
                    "length",
                    "geometry",
                ],
            )
            links = _table(ds, "links", ["bus0", "bus1", "p_nom", "geometry", "length"])
    except (OSError, ValueError) as exc:
        msg = f"{path.name} is not a readable pypsa network: {exc}"
        raise ChartRenderError(msg) from exc
    if buses.empty or "x" not in buses.columns:
        msg = f"{path.name} holds no buses"
        raise ChartRenderError(msg)
    return buses, lines, links


def _line_groups(
    lines: pd.DataFrame, buses: pd.DataFrame, window: Window, weight: float
) -> list[GridLines]:
    groups: list[GridLines] = []
    if lines.empty or "bus0" not in lines.columns:
        return groups
    whole = _geometries(lines, buses)
    fitted = _fit(whole, window)
    v_nom = lines["v_nom"].to_numpy(dtype=float)
    for role, keep in (("ac220", v_nom < _HIGH_KV), ("ac380", v_nom >= _HIGH_KV)):
        drawn: list[GridLine] = []
        circuits = 0
        km = 0.0
        mva = 0.0
        for i in np.flatnonzero(keep):
            geometry = fitted[i]
            if geometry is None:
                continue
            row = lines.iloc[i]
            s_nom = float(row.get("s_nom", 0.0) or 0.0)
            length = float(row.get("length", 0.0) or 0.0) or _km(whole[i])
            tip = f"{int(v_nom[i])} kV line, {s_nom:,.0f} MVA, {length:,.0f} km"
            width = round((_WIDTH_BASE + s_nom * _WIDTH_PER_MVA) * weight, 2)
            drawn.extend(GridLine(c, width, tip) for c in _polylines(geometry))
            circuits += 1
            km += length
            mva += s_nom
        if drawn:
            groups.append(
                GridLines(
                    role, drawn, circuits=circuits, km=round(km), capacity=round(mva)
                )
            )
    return groups


def _link_group(
    links: pd.DataFrame, buses: pd.DataFrame, window: Window, weight: float
) -> GridLines | None:
    if links.empty or "bus0" not in links.columns:
        return None
    whole = _geometries(links, buses)
    fitted = _fit(whole, window)
    drawn: list[GridLine] = []
    km = 0.0
    mw = 0.0
    for i, geometry in enumerate(fitted):
        if geometry is None:
            continue
        row = links.iloc[i]
        p_nom = float(row.get("p_nom", 0.0) or 0.0)
        length = float(row.get("length", 0.0) or 0.0) or _km(whole[i])
        if length < _MIN_LINK_KM:
            continue
        tip = f"DC link, {p_nom:,.0f} MW, {length:,.0f} km"
        width = round(_DC_WIDTH * weight, 2)
        drawn.extend(GridLine(c, width, tip) for c in _polylines(geometry))
        km += length
        mw += p_nom
    if not drawn:
        return None
    return GridLines(
        "dc", drawn, dashed=True, circuits=len(drawn), km=round(km), capacity=round(mw)
    )


def _substations(
    buses: pd.DataFrame, model_bus: pd.Series | None, window: Window
) -> Substations:
    inside = (
        (buses["x"] >= window.west)
        & (buses["x"] <= window.east)
        & (buses["y"] >= window.south)
        & (buses["y"] <= window.north)
    )
    if "substation_lv" in buses.columns:
        inside &= buses["substation_lv"].astype(bool) | (
            buses["v_nom"].astype(float) >= _HIGH_KV
        )
    by_bus: dict[str, list[tuple[float, float, str]]] = {}
    for name, row in buses[inside].iterrows():
        bus = str(model_bus.get(str(name), "")) if model_bus is not None else ""
        if bus == "nan":
            bus = ""
        folds = f", folds into {bus}" if bus else ""
        tip = f"Substation, {int(float(row['v_nom']))} kV{folds}"
        by_bus.setdefault(bus, []).append(
            (round(float(row["x"]), 4), round(float(row["y"]), 4), tip)
        )
    return Substations(by_bus)


def grid(
    files: LayerFiles, window: Window, zoom: int
) -> tuple[list[GridLines], Substations | None, int]:
    """The line groups inside the window, the substations (region scale only),
    and how many buses the base network has."""
    buses, lines, links = _read_tables(files.data)
    weight = _weight(zoom)
    groups = _line_groups(lines, buses, window, weight)
    dc = _link_group(links, buses, window, weight)
    if dc is not None:
        groups.append(dc)
    if not groups:
        msg = "no line of the base network lies inside the window"
        raise ChartRenderError(msg)
    substations = (
        _substations(buses, _model_bus(files), window)
        if zoom >= _SUBSTATIONS_AT_ZOOM
        else None
    )
    return groups, substations, len(buses)


def _csv(path: Path, columns: list[str]) -> pd.DataFrame:
    """One table of the prebuilt grid; its WKT is single-quoted, as pypsa-eur
    reads it."""
    try:
        return pd.read_csv(path, quotechar="'", usecols=lambda c: c in columns)
    except (OSError, ValueError) as exc:
        msg = f"{path.name} is not a prebuilt grid table: {exc}"
        raise ChartRenderError(msg) from exc


def _read_prebuilt(
    files: StoreFiles,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    buses = _csv(files.extra["buses"], ["bus_id", "voltage", "x", "y", "country"])
    lines = _csv(
        files.data,
        ["bus0", "bus1", "voltage", "s_nom", "length", "geometry"],
    )
    links = _csv(files.extra["links"], ["bus0", "bus1", "p_nom", "length", "geometry"])
    if buses.empty or not {"bus_id", "x", "y"} <= set(buses.columns):
        msg = f"{files.extra['buses'].name} holds no buses"
        raise ChartRenderError(msg)
    buses = buses.set_index(buses["bus_id"].astype(str)).rename(
        columns={"voltage": "v_nom"}
    )
    lines = lines.rename(columns={"voltage": "v_nom"})
    for table in (lines, links):
        if "length" in table.columns:
            # metres in the prebuilt release, km in a base network
            table["length"] = table["length"].astype(float) / 1000
    return buses, lines, links


def _of_countries(
    frame: pd.DataFrame, country: pd.Series, countries: Collection[str]
) -> pd.DataFrame:
    """The branches with an end in one of `countries`."""
    if frame.empty or "bus0" not in frame.columns:
        return frame
    ends = frame["bus0"].astype(str).map(country).isin(countries) | frame[
        "bus1"
    ].astype(str).map(country).isin(countries)
    return frame[ends.to_numpy()].reset_index(drop=True)


def existing_grid(
    files: StoreFiles,
    window: Window,
    zoom: int,
    countries: Collection[str] | None = None,
) -> tuple[list[GridLines], Substations | None, int]:
    """The prebuilt OpenStreetMap grid pypsa-eur builds its base network from:
    its line groups inside the window, its substations at region scale, and
    how many substations it has; `countries` (ISO codes) keeps the branches
    with an end in them and their substations."""
    every_bus, lines, links = _read_prebuilt(files)
    buses = every_bus
    if countries is not None and "country" in every_bus.columns:
        country = every_bus["country"].astype(str)
        lines = _of_countries(lines, country, countries)
        links = _of_countries(links, country, countries)
        buses = every_bus[country.isin(countries)]
    weight = _weight(zoom)
    # a branch's fallback segment may end abroad: every bus stays a candidate end
    groups = _line_groups(lines, every_bus, window, weight)
    dc = _link_group(links, every_bus, window, weight)
    if dc is not None:
        groups.append(dc)
    if not groups:
        msg = "no line of the grid lies inside the window"
        raise ChartRenderError(msg)
    substations = (
        _substations(buses, None, window) if zoom >= _SUBSTATIONS_AT_ZOOM else None
    )
    return groups, substations, len(buses)
