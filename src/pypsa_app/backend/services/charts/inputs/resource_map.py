"""The resource map: one input layer of a run drawn over its map context.

The deterministic script behind `::chart{source=resource_map ...}`: given the
run's files and a query (layer, tech, window, regions) it reads the layer at
the scale the window asks for (the OSM context's zoom: region, country,
continent), fits it to the window and hands it to `compilers/polygons.py`.
Polygon layers (CO2 storage, salt caverns) are clipped and simplified; the
weather-cell rasters (capacity factor, land availability) become cells or an
image through `cells.py` and `raster.py`; the plant list and the base grid
become points and strokes through `plants.py` and `grid.py`. Run as a module
it writes a gallery doc, so the look can be checked without the app.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import geopandas as gpd
import numpy as np
import pandas as pd
import shapely

from pypsa_app.backend.schemas.charts import (
    CarrierStyle,
    ChartData,
    ChartSpec,
    ResourceMapQuery,
    WindowBox,
    WindowRegion,
)
from pypsa_app.backend.services.charts.compilers.frames import color_key
from pypsa_app.backend.services.charts.compilers.geo import basemap
from pypsa_app.backend.services.charts.compilers.polygons import (
    Bands,
    Cells,
    Ground,
    Layer,
    Overlay,
    Points,
    Raster,
    Strokes,
    Window,
    polygons,
)
from pypsa_app.backend.services.charts.inputs import cells, osm, plants
from pypsa_app.backend.services.charts.inputs.files import (
    LayerFiles,
    layer_files,
    techs_of,
)
from pypsa_app.backend.services.charts.inputs.grid import grid
from pypsa_app.backend.services.charts.inputs.raster import availability_image
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.charts.titles import TECH_NAMES
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from pydantic import BaseModel

    from pypsa_app.backend.services.charts.inputs.osm import TileStore

__all__ = ["OFFLINE_NOTE", "SOURCE", "ResourceMapSource"]

# The note a spec carries when the tile server could not be reached; such a
# spec is drawn bare and never cached.
OFFLINE_NOTE = "drawn without map context: the tile server was not reachable"

# Simplification: half a pixel at the card width, in the window's degrees.
_PIXELS = 704 * 2
# The frame around a window, as a share of its extent, and at least this many degrees.
_PAD_SHARE = 0.05
_PAD_MIN = 0.05
_DECIMALS = 4
_WGS84 = 4326
# The bundled 110 m outline only serves as land beyond the run's countries on
# windows this wide (degrees): continent scale. Closer in, its coarse edges
# mislead more than they help, and the run's own shapes are the land.
_BACKDROP_MIN_WIDTH = 15.0

# CO2Stop: the fork's default `regional_co2_sequestration_potential.attribute`,
# by the kind each column is an estimate for.
_CO2_KINDS: Final[dict[str, str]] = {
    "gas field": "conservative estimate GAS Mt",
    "oil field": "conservative estimate OIL Mt",
    "saline aquifer": "conservative estimate aquifer Mt",
}
_NOT_COUNTED = "not counted"
_KIND_DIMENSION = "storage_kind"
# The canvas mockup's palette for the kinds; the client reads it off `carriers`.
_CO2_STYLES: Final[dict[str, CarrierStyle]] = {
    "saline aquifer": CarrierStyle(color="#f6c4d0", nice_name="Saline aquifer"),
    "gas field": CarrierStyle(color="#e0577a", nice_name="Depleted gas field"),
    "oil field": CarrierStyle(color="#8f1d3f", nice_name="Depleted oil field"),
    _NOT_COUNTED: CarrierStyle(color="#e39aae", nice_name="No conservative estimate"),
}
_SALT_VALUE = "capacity_per_area"
_SALT_TYPE = "storage_type"
_POLYGON_LAYERS = frozenset({"co2_storage", "salt_caverns"})
_PLANT_DIMENSION = "plant_kind"
_BUS_DIMENSION = "model_bus"
_SUBSTATION = "substation"
# The client ramp (chart-tokens `ramps`) each technology's bands take.
_RAMPS: Final[dict[str, str]] = {
    "onwind": "onwind",
    "offwind": "offwind",
    "offwind-ac": "offwind",
    "offwind-dc": "offwind",
    "offwind-float": "offwind",
    "solar": "solar",
    "solar-hsat": "solarHsat",
}
_AVAILABILITY_EDGES = [20.0, 40.0, 60.0, 80.0]
# The window zoom from which a map shows its region-scale detail: printed
# cell values, the 100 m eligibility image, substations.
_REGION_ZOOM = 9
# The hairline between weather cells by zoom (px): a continent's cells are a
# few px wide, so their seams stay faint.
_CELL_BORDER_AT: Final[dict[int, float]] = {5: 0.3, 7: 0.5, 9: 0.8}
# The legend's Natura 2000 swatch: diagonal stripes, as the image hatches it.
_HATCH_ICON = (
    "path://M12 9.74 L12 12 L9.74 12 Z M7.5 12 L5.24 12 L12 5.24 L12 7.5 Z "
    "M3 12 L0.74 12 L12 0.74 L12 3 Z M0 10.5 L0 8.24 L8.24 0 L10.5 0 Z "
    "M0 6 L0 3.74 L3.74 0 L6 0 Z M0 1.5 L0 0 L1.5 0 Z"
)
# Substations take their model bus's colour, the fullest bus first.
_BUS_COLOURS = ("#1f4e79", "#b4632a", "#3f7d4e", "#7a4f9a", "#2a8a8f", "#a13d5a")
_UNNAMED_BUS = "#7d7d7d"
_NATURA_LABEL = "Natura 2000, excluded"


@dataclass(frozen=True)
class _Drawn:
    """What a non-polygon layer contributes to its spec."""

    overlays: tuple[Overlay, ...]
    notes: list[str]
    carriers: dict[str, CarrierStyle]
    data: ChartData


@dataclass(frozen=True)
class _Sites:
    """A layer read into a tidy frame: one row per polygon."""

    frame: pd.DataFrame  # columns: name, kind, value, geometry
    unit: str


def _read(path: Path) -> gpd.GeoDataFrame:
    frame = gpd.read_file(path)
    if frame.crs is not None and frame.crs.to_epsg() != _WGS84:
        frame = frame.to_crs(_WGS84)
    return frame


def _clean(value: object) -> str | None:
    text = str(value).strip() if value is not None and not pd.isna(value) else ""
    return text if text and text != "0" else None


def _unique(labels: list[str]) -> list[str]:
    seen: dict[str, int] = {}
    out: list[str] = []
    for label in labels:
        seen[label] = seen.get(label, 0) + 1
        out.append(label if seen[label] == 1 else f"{label} ({seen[label]})")
    return out


def _co2_sites(frame: gpd.GeoDataFrame) -> _Sites:
    missing = [c for c in _CO2_KINDS.values() if c not in frame.columns]
    if missing:
        msg = f"the CO2 storage file lacks the columns {missing}"
        raise ChartRenderError(msg)
    estimates = frame[list(_CO2_KINDS.values())].fillna(0.0).astype(float)
    total = estimates.sum(axis=1)
    by_column = {v: k for k, v in _CO2_KINDS.items()}
    kind = estimates.idxmax(axis=1).map(by_column).where(total > 0, _NOT_COUNTED)
    labels = [
        _clean(unit) or _clean(trap) or str(name)
        for unit, trap, name in zip(
            frame.get("STORAGE_UNIT_NAME", pd.Series(index=frame.index, dtype=object)),
            frame.get("TRAP_NAME", pd.Series(index=frame.index, dtype=object)),
            frame.get("name", frame.index.astype(str)),
            strict=True,
        )
    ]
    tidy = pd.DataFrame(
        {
            "name": _unique(labels),
            "kind": kind.to_numpy(),
            "value": total.where(total > 0).to_numpy(),
            "geometry": frame.geometry.to_numpy(),
        }
    )
    return _Sites(tidy, "Mt CO₂")


def _salt_sites(frame: gpd.GeoDataFrame) -> _Sites:
    if _SALT_VALUE not in frame.columns:
        msg = f"the salt cavern file lacks the column {_SALT_VALUE!r}"
        raise ChartRenderError(msg)
    types = frame.get(_SALT_TYPE, pd.Series("salt", index=frame.index)).astype(str)
    values = frame[_SALT_VALUE].astype(float)
    labels = [f"{t} salt, {v:.0f} GWh/km²" for t, v in zip(types, values, strict=True)]
    tidy = pd.DataFrame(
        {
            "name": _unique(labels),
            "kind": types.to_numpy(),
            "value": values.round(1).to_numpy(),
            "geometry": frame.geometry.to_numpy(),
        }
    )
    return _Sites(tidy, "GWh/km²")


def _bounds(geometries: Any) -> tuple[float, float, float, float]:
    west, south, east, north = (float(v) for v in shapely.total_bounds(geometries))
    if not all(math.isfinite(v) for v in (west, south, east, north)):
        msg = "the shapes have no extent to frame"
        raise ChartRenderError(msg)
    return west, south, east, north


def _window(query: ResourceMapQuery, files: LayerFiles) -> Window:
    if isinstance(query.window, WindowBox):
        west, south, east, north = query.window.bbox
        if not (west < east and south < north):
            msg = (
                "window.bbox must be [west, south, east, north] with "
                "west < east and south < north"
            )
            raise ChartRenderError(msg)
    elif isinstance(query.window, WindowRegion):
        west, south, east, north = _region_bounds(query.window.region, files)
    else:
        west, south, east, north = _bounds(
            _read(files.europe_shape).geometry.to_numpy()
        )
    pad_lon = max(_PAD_MIN, (east - west) * _PAD_SHARE)
    pad_lat = max(_PAD_MIN, (north - south) * _PAD_SHARE)
    return Window(west - pad_lon, south - pad_lat, east + pad_lon, north + pad_lat)


def _region_bounds(name: str, files: LayerFiles) -> tuple[float, float, float, float]:
    countries = _read(files.country_shapes)
    hit = countries[countries["name"].astype(str) == name]
    if hit.empty:
        regions = _read(files.onshore_regions)
        hit = regions[regions["name"].astype(str) == name]
        if hit.empty:
            known = ", ".join(sorted(countries["name"].astype(str)))
            msg = (
                f"no country or model region named {name!r} in this run; "
                f"its countries: {known}; its regions are the bus names"
            )
            raise ChartRenderError(msg)
    return _bounds(hit.geometry.to_numpy())


def _polygonal(geometry: Any) -> Any:
    """Only the polygon parts of a clipped geometry, or None when nothing is left."""
    if geometry is None or geometry.is_empty:
        return None
    if geometry.geom_type in ("Polygon", "MultiPolygon"):
        return geometry
    parts = [
        p
        for p in shapely.get_parts(geometry)
        if p.geom_type in ("Polygon", "MultiPolygon")
    ]
    return shapely.union_all(parts) if parts else None


def _fit(geometries: Any, window: Window) -> tuple[list[Any], float]:
    """Each geometry clipped to the window and simplified to the card's pixel,
    None where nothing of it is inside; and the tolerance used."""
    tolerance = round((window.east - window.west) / _PIXELS, 5)
    # digitised inputs carry self-touching rings; GEOS refuses to clip or merge those
    valid = shapely.make_valid(np.asarray(geometries, dtype=object))
    clipped = shapely.clip_by_rect(
        valid,
        window.west,
        window.south,
        window.east,
        window.north,
    )
    simplified = shapely.simplify(clipped, tolerance, preserve_topology=True)
    rounded = shapely.set_precision(simplified, 10**-_DECIMALS, mode="pointwise")
    return [_polygonal(g) for g in rounded], tolerance


def _feature(name: str, geometry: Any) -> dict[str, Any]:
    return {
        "type": "Feature",
        "properties": {"name": name},
        "geometry": shapely.geometry.mapping(geometry),
    }


def _outline(path: Path, window: Window) -> list[dict[str, Any]]:
    """The run's shapes fitted to the window."""
    shapes = _read(path)
    return _fitted_features(
        shapes["name"].astype(str), shapes.geometry.to_numpy(), window
    )


def _covered(path: Path) -> Any:
    """The union of the run's country shapes: the land it draws itself."""
    geometries = shapely.make_valid(_read(path).geometry.to_numpy())
    return shapely.union_all(geometries)


def _backdrop(window: Window, country_shapes: Path) -> list[dict[str, Any]] | None:
    """The bundled Europe outline inside the window, less the land the run's own
    shapes cover; none on a window too narrow for its 110 m edges."""
    if window.east - window.west < _BACKDROP_MIN_WIDTH:
        return None
    covered = _covered(country_shapes)
    features = basemap()["features"]
    names = [str(f["properties"].get("name", i)) for i, f in enumerate(features)]
    geometries = [
        shapely.difference(shapely.geometry.shape(f["geometry"]), covered)
        for f in features
    ]
    return _fitted_features(names, geometries, window)


def _fitted_features(
    names: Any, geometries: Any, window: Window
) -> list[dict[str, Any]]:
    fitted, _ = _fit(geometries, window)
    return [
        _feature(str(name), g)
        for name, g in zip(names, fitted, strict=True)
        if g is not None
    ]


class _Default:
    """The marker for "the app's own tile store"."""


_DEFAULT = _Default()


class ResourceMapSource:
    """One input layer of a run (CO2 storage sites, salt caverns) as polygons on
    the run's land outline, framed on the whole model or one window."""

    name: Final = "resource_map"
    description = (
        "A run's input data on a map, from the files pypsa-eur reads, no "
        "network needed: co2_storage draws the geological CO2 storage sites "
        "(CO2Stop) coloured by kind with the sites the run does not count "
        "hollow; salt_caverns draws the salt structures fit for hydrogen caverns "
        "shaded by storage per km². Frame the whole model, a country, a model "
        "region or a bbox; the polygons are clipped and simplified to the frame, "
        "over the coast, water, forest, towns, roads and borders of the frame."
    )
    query_model = ResourceMapQuery

    def files(self, query: BaseModel, workdir: Path) -> list[Path]:
        assert isinstance(query, ResourceMapQuery)  # noqa: S101
        return layer_files(workdir, query.run, query.layer, query.tech).all()

    def render(
        self,
        form: str,
        query: BaseModel,
        workdir: Path,
        *,
        tiles: TileStore | _Default | None = _DEFAULT,
    ) -> ChartSpec:
        """The layer's spec; `tiles` overrides the app's tile store (None draws
        the map bare)."""
        assert isinstance(query, ResourceMapQuery)  # noqa: S101
        store = osm.default_store() if isinstance(tiles, _Default) else tiles
        files = layer_files(workdir, query.run, query.layer, query.tech)
        window = _window(query, files)
        context = osm.context_for(window, store) if store is not None else None
        zoom = context.zoom if context is not None else osm.zoom_for(window)
        shaded = query.layer == "salt_caverns"
        unit: str | None = None
        layers: list[Layer] = []
        overlays: tuple[Overlay, ...] = ()
        notes: list[str] = []
        carriers: dict[str, CarrierStyle] = {}
        data: ChartData
        if query.layer in _POLYGON_LAYERS:
            raw = _read(files.data)
            sites = (
                _co2_sites(raw) if query.layer == "co2_storage" else _salt_sites(raw)
            )
            fitted, _ = _fit(sites.frame["geometry"].to_numpy(), window)
            frame = sites.frame.assign(geometry=fitted)
            outside = int(frame["geometry"].isna().sum())
            frame = frame[frame["geometry"].notna()].reset_index(drop=True)
            if frame.empty:
                msg = "no polygon of this layer lies inside the window"
                raise ChartRenderError(msg)
            layers = [self._shaded_layer(frame)] if shaded else self._kind_layers(frame)
            unit = sites.unit
            carriers = {} if shaded else dict(_CO2_STYLES)
            notes.append(f"{len(frame)} polygons drawn")
            if outside:
                notes.append(f"{outside} polygons of the layer lie outside the window")
            if not shaded:
                hollow = int((frame["kind"] == _NOT_COUNTED).sum())
                if hollow:
                    notes.append(
                        f"{hollow} sites have no conservative estimate, so the run "
                        "reads nothing there; drawn hollow"
                    )
            data = ChartData(
                columns=["name", "kind", "value"],
                rows=[
                    [str(n), str(k), None if pd.isna(v) else float(v)]
                    for n, k, v in zip(
                        frame["name"], frame["kind"], frame["value"], strict=True
                    )
                ],
            )
        else:
            drawn_layer = _overlay_layer(query, files, window, zoom)
            overlays = drawn_layer.overlays
            notes.extend(drawn_layer.notes)
            carriers = drawn_layer.carriers
            data = drawn_layer.data
        outline = _outline(files.country_shapes, window)
        regions = (
            [
                *_outline(files.onshore_regions, window),
                *_outline(files.offshore_regions, window),
            ]
            if query.regions
            else None
        )
        ground = Ground(
            outline,
            regions,
            backdrop=None if context else _backdrop(window, files.country_shapes),
        )
        drawn, maps = polygons(
            layers,
            ground,
            window,
            unit=unit,
            shaded=shaded,
            context=context,
            overlays=overlays,
        )
        if context is not None:
            notes.append(f"map context: OSM z{context.zoom}, {context.tiles} tiles")
        elif store is not None:
            notes.append(OFFLINE_NOTE)
        return ChartSpec(
            source=self.name,
            form=form,
            option=drawn.option,
            height=drawn.height,
            maps=maps,
            unit=unit,
            notes=notes,
            carriers=carriers,
            data=data,
        )

    @staticmethod
    def _kind_layers(frame: pd.DataFrame) -> list[Layer]:
        # hollow first, so the counted sites draw on top of them
        order = [_NOT_COUNTED, *(k for k in _CO2_KINDS if k != _NOT_COUNTED)]
        layers: list[Layer] = []
        for kind in order:
            part = frame[frame["kind"] == kind]
            if part.empty:
                continue
            layers.append(
                Layer(
                    name=kind,
                    features=[
                        _feature(str(n), g)
                        for n, g in zip(part["name"], part["geometry"], strict=True)
                    ],
                    values=[None if pd.isna(v) else float(v) for v in part["value"]],
                    color_key=color_key(_KIND_DIMENSION, kind),
                    hollow=kind == _NOT_COUNTED,
                )
            )
        return layers

    @staticmethod
    def _shaded_layer(frame: pd.DataFrame) -> Layer:
        return Layer(
            name="salt caverns",
            features=[
                _feature(str(n), g)
                for n, g in zip(frame["name"], frame["geometry"], strict=True)
            ],
            values=[None if pd.isna(v) else float(v) for v in frame["value"]],
        )


def _tech_name(tech: str) -> str:
    return TECH_NAMES.get(tech, tech)


def _pct(value: float) -> str:
    return f"{value:.0f}%"


def _cell_border(zoom: int) -> float:
    return _CELL_BORDER_AT[max((z for z in _CELL_BORDER_AT if z <= zoom), default=5)]


def _capacity_factor(files: LayerFiles, tech: str, window: Window, zoom: int) -> _Drawn:
    regions_path = (
        files.offshore_regions if cells.offshore(tech) else files.onshore_regions
    )
    regions = _read(regions_path).geometry.to_numpy()
    grid_cells = cells.capacity_cells(files, tech, window, regions)
    name = _tech_name(tech)
    values = [v for _, _, v, _ in grid_cells.items]
    open_values = [v for _, _, v, o in grid_cells.items if o > 0]
    faded = len(values) - len(open_values)
    items = [
        (
            lon,
            lat,
            value,
            open_ <= 0,
            f"{value:.1f}% capacity factor, "
            + (
                f"{open_ * 100:.0f}% of the cell open to {name}"
                if open_ > 0
                else f"no land open to {name}"
            ),
        )
        for lon, lat, value, open_ in grid_cells.items
    ]
    bands = Bands(
        edges=cells.bands(open_values or values),
        ramp=_RAMPS[tech],
        faded=f"faded: no land open to {name}" if faded else None,
        title="Capacity factor",
    )
    overlay = Cells(
        name=f"capacity factor, {name}",
        size=grid_cells.size,
        items=items,
        bands=bands,
        label=zoom >= _REGION_ZOOM,
        border=_cell_border(zoom),
        # a region's cells are the map: its borders and towns go under them
        over=zoom >= _REGION_ZOOM,
    )
    span = f"{min(values):.0f}-{max(values):.0f}% capacity factor"
    scope = f" over the {len(open_values)} cells with open land" if faded else ""
    notes = [
        f"{len(values)} weather cells of {grid_cells.size:g}°, {name}: {span}{scope}"
    ]
    if faded:
        notes.append(f"{faded} cells with no land open to {name} are faded")
    if zoom < _REGION_ZOOM:
        notes.append("values print on the cells at region scale")
    return _Drawn(
        (overlay,),
        notes,
        {},
        ChartData(
            columns=["lon", "lat", "capacity_factor", "open_share"],
            rows=[[lon, lat, v, o] for lon, lat, v, o in grid_cells.items],
        ),
    )


def _land_availability(
    files: LayerFiles, tech: str, window: Window, zoom: int
) -> _Drawn:
    name = _tech_name(tech)
    eligibility = next(
        (
            files.extra[f"eligibility:{t}"]
            for t in techs_of(tech)
            if f"eligibility:{t}" in files.extra
        ),
        None,
    )
    if zoom >= _REGION_ZOOM and eligibility is not None:
        image = availability_image(eligibility, window)
        open_label = f"Open to {name}"
        raster = Raster(
            image.light,
            image.dark,
            image.west,
            image.south,
            image.east,
            image.north,
            legend=(
                (open_label, "open", None),
                (_NATURA_LABEL, "natura", _HATCH_ICON),
            ),
        )
        notes = [
            (
                f"the run's exclusion rules for {name} at the excluder's resolution: "
                f"{_pct(image.open_share * 100)} of the land in view is open, "
                f"{_pct(image.natura_share * 100)} is Natura 2000 (hatched)"
            ),
            f"image {image.columns} by {image.rows} px",
        ]
        # the legend names as written, not title-cased as unknown names are
        keyed = {
            open_label: CarrierStyle(color="#7fa0d6", nice_name=open_label),
            _NATURA_LABEL: CarrierStyle(color="#2e6e40", nice_name=_NATURA_LABEL),
        }
        return _Drawn(
            (raster,),
            notes,
            keyed,
            ChartData(
                columns=["open_share", "natura_share"],
                rows=[[image.open_share, image.natura_share]],
            ),
        )
    regions_path = (
        files.offshore_regions if cells.offshore(tech) else files.onshore_regions
    )
    regions = _read(regions_path).geometry.to_numpy()
    grid_cells = cells.availability_cells(files, tech, window, regions)
    items = [
        (lon, lat, value, False, f"{value:.0f}% of the cell open to {name}")
        for lon, lat, value, _ in grid_cells.items
    ]
    bands = Bands(
        edges=list(_AVAILABILITY_EDGES),
        ramp=_RAMPS[tech],
        excluded="Excluded",
        title="Share of the cell open",
    )
    overlay = Cells(
        name=f"land open to {name}",
        size=grid_cells.size,
        items=items,
        bands=bands,
        border=_cell_border(zoom),
    )
    values = [v for _, _, v, _ in grid_cells.items]
    mean = sum(values) / len(values)
    notes = [
        (
            f"{len(values)} weather cells of {grid_cells.size:g}° in the run's "
            f"regions, {_pct(mean)} of their area open to {name} on average"
        )
    ]
    if zoom >= _REGION_ZOOM:
        notes.append(
            "the run keeps no eligibility grid at the excluder's resolution "
            "(atlite.save_availability_grid), so the weather cells stand in"
        )
    return _Drawn(
        (overlay,),
        notes,
        {},
        ChartData(
            columns=["lon", "lat", "open_share"],
            rows=[[lon, lat, o] for lon, lat, _, o in grid_cells.items],
        ),
    )


def _mw_floor(zoom: int) -> str:
    return f"{plants.min_mw(zoom):,.0f} MW"


def _plant_overlays(path: Path, window: Window, zoom: int) -> _Drawn:
    groups = plants.plants(path, window, zoom)
    overlays = tuple(
        Points(
            name=g.kind,
            items=[(p.lon, p.lat, p.size, p.tip) for p in g.points],
            color_key=color_key(_PLANT_DIMENSION, g.kind),
            symbol="rect" if g.square else "circle",
            opacity=g.opacity,
            border=0.8 if zoom >= _REGION_ZOOM else 0.5,
            top=True,
        )
        for g in groups
    )
    carriers = {g.kind: plants.KIND_STYLES[g.kind] for g in groups}
    big = [g for g in groups if not g.square and g.kind not in ("onwind", "offwind")]
    summed = [g for g in groups if g not in big]
    n_big = sum(len(g.points) for g in big)
    big_mw = sum(g.capacity_mw for g in big)
    notes = [
        (
            f"{n_big} plants in {len(big)} kinds, {big_mw / 1000:,.1f} GW in view "
            f"(the smallest {_mw_floor(zoom)}); circle area in proportion to capacity"
        )
    ]
    if summed:
        cell_km = plants.cell_km(zoom)
        parts = ", ".join(
            f"{plants.KIND_STYLES[g.kind].nice_name} {g.capacity_mw / 1000:,.1f} GW "
            f"in {len(g.points)} cells"
            for g in summed
        )
        notes.append(
            f"wind turbines and solar parks summed per {cell_km:g} km: {parts}"
        )
    else:
        notes.append(
            "wind and solar left out at this scale: tens of thousands of small units"
        )
    return _Drawn(
        overlays,
        notes,
        carriers,
        ChartData(
            columns=["kind", "capacity_mw", "points"],
            rows=[[g.kind, g.capacity_mw, len(g.points)] for g in groups],
        ),
    )


def _grid_overlays(files: LayerFiles, window: Window, zoom: int) -> _Drawn:
    groups, substations, n_buses = grid(files, window, zoom)
    overlays: list[Overlay] = [
        Strokes(
            role=g.role,
            items=[(line.coords, line.width, line.tip) for line in g.lines],
            dashed=g.dashed,
        )
        for g in groups
    ]
    carriers: dict[str, CarrierStyle] = {}
    labels = {"ac380": "380 kV", "ac220": "220 kV", "dc": "DC links"}
    notes = [
        "; ".join(
            f"{labels[g.role]}: {g.circuits} {'links' if g.dashed else 'circuits'}, "
            f"{g.km:,.0f} km, {g.capacity:,.0f} {'MW' if g.dashed else 'MVA'}"
            for g in groups
        )
    ]
    rows: list[list[Any]] = [[g.role, g.circuits, g.km, g.capacity] for g in groups]
    if substations is not None:
        counts = {bus: len(items) for bus, items in substations.by_bus.items()}
        # the fullest bus first, the unnamed substations last
        ordered = sorted(counts, key=lambda b: (-counts[b], b == "", b))
        for i, bus in enumerate(ordered):
            key = bus or _SUBSTATION
            overlays.append(
                Points(
                    name=key,
                    items=[
                        (lon, lat, 5.8, tip)
                        for lon, lat, tip in substations.by_bus[bus]
                    ],
                    color_key=color_key(_BUS_DIMENSION, key),
                    opacity=1.0,
                    border=1.0,
                    over=True,
                )
            )
            carriers[key] = CarrierStyle(
                color=_BUS_COLOURS[i % len(_BUS_COLOURS)] if bus else _UNNAMED_BUS,
                nice_name=f"Substations folding into {bus}" if bus else "Substations",
            )
        total = sum(counts.values())
        named = {b: n for b, n in counts.items() if b}
        if named:
            listed = ", ".join(
                f"{b} ({n})" for b, n in sorted(named.items(), key=lambda kv: -kv[1])
            )
            word = "bus" if len(named) == 1 else "buses"
            notes.append(
                f"{total} substations fold into {len(named)} model {word}: {listed}"
            )
        else:
            notes.append(f"{total} substations; no busmap names their model bus")
    else:
        notes.append(
            f"{n_buses} substations in the base network, drawn at region scale"
        )
    return _Drawn(
        tuple(overlays),
        notes,
        carriers,
        ChartData(columns=["role", "count", "km", "capacity"], rows=rows),
    )


def _overlay_layer(
    query: ResourceMapQuery, files: LayerFiles, window: Window, zoom: int
) -> _Drawn:
    if query.layer == "capacity_factor":
        return _capacity_factor(files, query.tech, window, zoom)
    if query.layer == "land_availability":
        return _land_availability(files, query.tech, window, zoom)
    if query.layer == "power_plants":
        return _plant_overlays(files.data, window, zoom)
    base = _grid_overlays(files, window, zoom)
    if query.layer == "grid":
        return base
    on_top = _plant_overlays(files.extra["plants"], window, zoom)
    return _Drawn(
        (*base.overlays, *on_top.overlays),
        [*base.notes, *on_top.notes],
        {**base.carriers, **on_top.carriers},
        ChartData(
            columns=["kind", "count", "capacity"],
            rows=[*base.data.rows, *([k, n, c] for k, c, n in on_top.data.rows)],
        ),
    )


SOURCE = ResourceMapSource()


def main(argv: list[str] | None = None) -> None:
    """Write one gallery doc (`{case, source, form, networks, spec}`) for a layer."""
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("--workdir", required=True, type=Path)
    parser.add_argument("--run", default="")
    parser.add_argument(
        "--layer",
        required=True,
        choices=[
            "co2_storage",
            "salt_caverns",
            "capacity_factor",
            "land_availability",
            "power_plants",
            "grid",
            "plants_on_grid",
        ],
    )
    parser.add_argument("--tech", default="onwind")
    parser.add_argument("--region", help="a country code or model region name")
    parser.add_argument("--bbox", nargs=4, type=float, metavar=("W", "S", "E", "N"))
    parser.add_argument(
        "--regions", action="store_true", help="draw the model region borders"
    )
    parser.add_argument("--case", default=None, help="the doc's case name")
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument(
        "--tiles",
        type=Path,
        help="a tile cache folder to read the map context from (default: the app's)",
    )
    parser.add_argument(
        "--no-context", action="store_true", help="draw the map without OSM context"
    )
    args = parser.parse_args(argv)
    window: dict[str, Any] | None = None
    if args.bbox:
        window = {"bbox": args.bbox}
    elif args.region:
        window = {"region": args.region}
    query = ResourceMapQuery(
        layer=args.layer,
        tech=args.tech,
        run=args.run,
        window=window,
        regions=args.regions,
    )
    tiles: TileStore | _Default | None = _DEFAULT
    if args.no_context:
        tiles = None
    elif args.tiles:
        tiles = osm.DiskTileStore(args.tiles, settings.osm_tiles_url)
    spec = SOURCE.render("map", query, args.workdir, tiles=tiles)
    case = args.case or f"resource-map-{args.layer}-{args.tech}"
    doc: dict[str, Any] = {
        "case": case,
        "source": SOURCE.name,
        "form": "map",
        "networks": [],
        "spec": spec.model_dump(mode="json"),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(doc))
    payload = len(json.dumps(spec.maps)) + len(json.dumps(spec.option))
    sys.stdout.write(
        f"{case}: {spec.height}px, payload {payload / 1e6:.2f} MB, notes {spec.notes}\n"
    )


if __name__ == "__main__":
    main()
