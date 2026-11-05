"""The resource map: one input layer of a run drawn over its map context.

The deterministic script behind `::chart{source=resource_map ...}`: given the
run's files and a query (layer, tech, window, regions, by) it reads the layer at
the scale the window asks for (the OSM context's zoom: region, country,
continent), fits it to the window and hands it to `compilers/polygons.py`.
Polygon layers (CO2 storage, salt caverns) are clipped and simplified; the
weather-cell rasters (capacity factor, land availability) become cells or an
image through `cells.py` and `raster.py`; the per-region profiles (capacity
factor and potential by region) fill the model regions through `profiles.py`
and `shapes.py`; the plant list and the base grid become points and strokes
through `plants.py` and `grid.py`. Run as a module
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

import pandas as pd
import shapely

from pypsa_app.backend.schemas.charts import (
    CarrierStyle,
    ChartData,
    ChartSpec,
    ResourceMapQuery,
    WindowBox,
    WindowCountries,
    WindowRegion,
)
from pypsa_app.backend.services.charts.compilers.frames import color_key
from pypsa_app.backend.services.charts.compilers.geo import basemap
from pypsa_app.backend.services.charts.compilers.polygons import (
    Bands,
    Cells,
    Choropleth,
    Ground,
    Layer,
    Overlay,
    Points,
    Raster,
    Region,
    SizeKey,
    Strokes,
    Window,
    polygons,
)
from pypsa_app.backend.services.charts.inputs import (
    cells,
    heat,
    industry,
    osm,
    plants,
    windows,
)
from pypsa_app.backend.services.charts.inputs.files import (
    STORE_LAYERS,
    LayerFiles,
    StoreFiles,
    layer_files,
    store_files,
    store_tech,
    techs_of,
)
from pypsa_app.backend.services.charts.inputs.grid import (
    GridLines,
    Substations,
    existing_grid,
    grid,
)
from pypsa_app.backend.services.charts.inputs.profiles import region_values
from pypsa_app.backend.services.charts.inputs.raster import (
    ClassRole,
    availability_image,
    landcover_image,
    ruled_land_image,
)
from pypsa_app.backend.services.charts.inputs.shapes import (
    COUNTRY_NAMES,
    feature,
    fit,
    fitted_features,
    model_regions,
    outline,
    read_shapes,
    region_areas,
    region_title,
)
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.charts.titles import TECH_NAMES
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import geopandas as gpd
    from pydantic import BaseModel

    from pypsa_app.backend.services.charts.inputs.osm import TileStore

__all__ = ["OFFLINE_NOTE", "SOURCE", "ResourceMapSource"]

OFFLINE_NOTE = osm.OFFLINE_NOTE

# The frame around a window, as a share of its extent, and at least this many degrees.
_PAD_SHARE = 0.05
_PAD_MIN = 0.05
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
_SECTOR_DIMENSION = "industry_sector"
# The store layers whose map names cities whenever the window frames something
# smaller than the continent: a country too wide for the country scale
# (France, Norway, several countries) still gets towns to read its sites
# against. With a country focus only the focus countries' towns are named,
# their coast reached by `_PLACE_REACH` degrees out to sea (Natural Earth's
# coastline cuts off harbour cities such as Rotterdam and Le Havre).
_LABELLED_STORE_LAYERS = frozenset({"industry_sites"})
_PLACE_REACH = 0.1
# The model's countries the industrial sites table has no source for: no ETS
_NO_INDUSTRY_SOURCE: Final = frozenset({"AL", "BA", "CH", "ME", "MK", "RS", "XK"})
# The least MW a plant note names (less reads as noise).
_NOTED_MW: Final = 50.0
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
# The seam between model regions by zoom (px), and the band of the regions
# pypsa-eur leaves out (under its minimum capacity factor or potential).
_SEAM_AT: Final[dict[int, float]] = {5: 0.5, 7: 0.7, 9: 1.0}
_NOT_IN_MODEL = "Not in the model"
_NO_FIGURE = "No figure"
# The year build_nuts3_shapes reads ARDECO's population for (its POP_YEAR).
_POP_YEAR: Final = 2019
_DH_OPACITY: Final = 0.9
# The countries whose district heating share a note names at most.
_NAMED_SHARES: Final = 6
# What the model does for a country without areas, by
# `dh_areas.handle_missing_countries`.
_DH_MISSING: Final = {
    "fill": ": the model takes their whole onshore regions as district heating "
    "area (dh_areas.handle_missing_countries: fill)",
    "ignore": ": the model gives them no district heating "
    "(dh_areas.handle_missing_countries: ignore)",
}
# The model's least usable heat: the hydrothermal floor for the shallow
# depths, the enhanced-geothermal (EGS) floor from `_EGS_DEPTH_KM` down, where
# the model drills for power and industrial process heat (the schema's depth 5
# is "enhanced geothermal"). The floors drive each depth's note; the colour
# legend is one fixed scale shared by every depth, with both floors among its
# edges, so a deeper map reads hotter than a shallower one instead of each
# starting its own scale at its own floor and looking alike.
_MIN_HEAT_C: Final = 70.0
_MIN_EGS_C: Final = 150.0
_EGS_DEPTH_KM: Final = 5
_TEMP_EDGES: Final = (70.0, 110.0, 150.0, 190.0, 230.0)
_ADM1_COUNTRIES: Final = ("BA", "MD", "UA", "XK")
# Below the choropleth default (0.92): the towns, roads and rivers under the
# regions read through, so a dense region shows where its people are.
_POPULATION_OPACITY: Final = 0.8
_NATURA_LABEL = "Natura 2000, excluded"
# CORINE's artificial surfaces as pypsa-eur's onshore wind distance rule reads
# them (grid codes 1 to 6); the colours mirror the map tokens `urban` and
# `industrial` of chart-tokens.json, light and dark, since an image carries
# its own.
_CORINE_ROLES: Final = (
    ClassRole(
        role="urban",
        label="Urban fabric (CORINE 1-2)",
        codes=frozenset({1, 2}),
        light="#c8553d",
        dark="#e07a63",
    ),
    ClassRole(
        role="industrial",
        label="Industry, commerce and transport (CORINE 3-6)",
        codes=frozenset({3, 4, 5, 6}),
        light="#5b4a8a",
        dark="#9b87d1",
    ),
)
# CORINE in groups, in its own order, for the land cover a technology's rule
# reads (the class numbers in the notes and data, short names in the legend);
# urban and industry in i01's colours. The colours mirror the map tokens of
# chart-tokens.json, light and dark.
_LAND_GROUPS: Final = (
    ClassRole(
        role="urban",
        label="Towns",
        codes=frozenset({1, 2}),
        light="#c8553d",
        dark="#e07a63",
    ),
    ClassRole(
        role="industrial",
        label="Industry and transport",
        codes=frozenset({3, 4, 5, 6}),
        light="#5b4a8a",
        dark="#9b87d1",
    ),
    ClassRole(
        role="lcArtificial",
        label="Mines, dumps, parks",
        codes=frozenset(range(7, 12)),
        light="#d99a8a",
        dark="#b77566",
    ),
    ClassRole(
        role="lcFarmland",
        label="Farmland",
        codes=frozenset(range(12, 23)),
        light="#e6d38a",
        dark="#b8a75e",
    ),
    ClassRole(
        role="lcForest",
        label="Forest",
        codes=frozenset(range(23, 26)),
        light="#5f8f4e",
        dark="#4f7d41",
    ),
    ClassRole(
        role="lcGrass",
        label="Grass and shrub",
        codes=frozenset(range(26, 30)),
        light="#a9c27a",
        dark="#8aa261",
    ),
    ClassRole(
        role="lcBare",
        label="Rock, sand, ice",
        codes=frozenset(range(30, 35)),
        light="#c9bfae",
        dark="#8f8676",
    ),
    ClassRole(
        role="lcWetland",
        label="Wetlands",
        codes=frozenset(range(35, 40)),
        light="#7fb3a8",
        dark="#5f9488",
    ),
    ClassRole(
        role="lcWater",
        label="Water",
        codes=frozenset(range(40, 44)),
        light="#6fa3d1",
        dark="#4f84b3",
    ),
)
# The stripes over a class a technology may not use, and the flat grey wash
# over the ring it keeps from built-up land (map tokens `lcExcluded` and
# `lcRing`), light and dark: two textures, so the two exclusions never look
# alike and the open land is the only land in full colour.
_LAND_INKS: Final = {
    "light": {"excluded": "#2b2b2b", "ring": "#8c8791"},
    "dark": {"excluded": "#e8e8e8", "ring": "#5f5a66"},
}
# A share under this (of the land in view) leaves its group out of the legend.
_LEGEND_MIN_SHARE = 0.0005
# Store layers: a land-cover pixel counts when it lies on the focus land, this
# far (degrees) past the coarse outline; a weather cell counts for an onshore
# technology when its centre lies on the outline itself, and for an offshore
# one when it lies at sea within reach of the focus coast.
_ONSHORE_SLACK = 0.15
_OFFSHORE_REACH = 2.5
_GRID_LABELS: Final = {"ac380": "380 kV", "ac220": "220 kV", "dc": "DC links"}
_PREBUILT_LABELS: Final = {
    "ac380": "300 kV and above",
    "ac220": "below 300 kV",
    "dc": "DC links",
}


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
    elif isinstance(query.window, WindowCountries):
        west, south, east, north = _countries_bounds(query.window.countries, files)
    else:
        west, south, east, north = _bounds(
            read_shapes(files.europe_shape).geometry.to_numpy()
        )
    pad_lon = max(_PAD_MIN, (east - west) * _PAD_SHARE)
    pad_lat = max(_PAD_MIN, (north - south) * _PAD_SHARE)
    return Window(west - pad_lon, south - pad_lat, east + pad_lon, north + pad_lat)


def _region_bounds(name: str, files: LayerFiles) -> tuple[float, float, float, float]:
    countries = read_shapes(files.country_shapes)
    hit = countries[countries["name"].astype(str) == name]
    if hit.empty:
        regions = read_shapes(files.onshore_regions)
        hit = regions[regions["name"].astype(str) == name]
        if hit.empty:
            known = ", ".join(sorted(countries["name"].astype(str)))
            msg = (
                f"no country or model region named {name!r} in this run; "
                f"its countries: {known}; its regions are the bus names"
            )
            raise ChartRenderError(msg)
    return _bounds(hit.geometry.to_numpy())


def _countries_bounds(
    names: list[str], files: LayerFiles
) -> tuple[float, float, float, float]:
    countries = read_shapes(files.country_shapes)
    hit = countries[countries["name"].astype(str).isin([n.upper() for n in names])]
    if hit.empty:
        known = ", ".join(sorted(countries["name"].astype(str)))
        msg = (
            f"none of {', '.join(names)} is a country of this run; "
            f"its countries: {known}"
        )
        raise ChartRenderError(msg)
    return _bounds(hit.geometry.to_numpy())


def _covered(path: Path) -> Any:
    """The union of the run's country shapes: the land it draws itself."""
    geometries = shapely.make_valid(read_shapes(path).geometry.to_numpy())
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
    return fitted_features(names, geometries, window)


class _Default:
    """The marker for "the app's own tile store"."""


_DEFAULT = _Default()


class ResourceMapSource:
    """One input layer of a run (CO2 storage sites, salt caverns) as polygons on
    the run's land outline, framed on the whole model or one window."""

    name: Final = "resource_map"
    description = (
        "A run's input data on a map, from the files pypsa-eur reads, no network "
        "needed: co2_storage draws the geological CO2 storage sites (CO2Stop) "
        "coloured by kind with the sites the run does not count hollow; "
        "salt_caverns draws the salt structures fit for hydrogen caverns shaded by "
        "storage per km²; capacity_factor the mean capacity factor of a technology "
        "per weather cell, or per model region with by=region; potential the "
        "capacity each model region could host; land_availability, power_plants, "
        "grid and plants_on_grid the land open after exclusions, the existing "
        "plants and the base grid. Frame the whole model, a country, a model region"
        " or a bbox; the polygons are clipped and simplified to the frame, over the"
        " coast, water, forest, towns, roads and borders of the frame."
    )
    query_model = ResourceMapQuery

    def files(self, query: BaseModel, workdir: Path) -> list[Path]:
        assert isinstance(query, ResourceMapQuery)  # noqa: S101
        if query.layer in STORE_LAYERS:
            return store_files(query.layer, query.tech, query.cutout).all()
        return layer_files(
            workdir, query.run, query.layer, query.tech, by=query.by
        ).all()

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
        _check_by(query)
        if query.layer in STORE_LAYERS:
            return self._render_store(form, query, store)
        files = layer_files(workdir, query.run, query.layer, query.tech, by=query.by)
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
            raw = read_shapes(files.data)
            sites = (
                _co2_sites(raw) if query.layer == "co2_storage" else _salt_sites(raw)
            )
            fitted, _ = fit(sites.frame["geometry"].to_numpy(), window)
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
        land = outline(files.country_shapes, window)
        regions = (
            [
                *outline(files.onshore_regions, window),
                *outline(files.offshore_regions, window),
            ]
            if query.regions
            else None
        )
        ground = Ground(
            land,
            regions,
            backdrop=None if context else _backdrop(window, files.country_shapes),
        )
        return self._finish(
            form,
            _Drawn(overlays, notes, carriers, data),
            layers=layers,
            ground=ground,
            window=window,
            context=context,
            store=store,
            unit=unit,
            shaded=shaded,
        )

    def _render_store(
        self, form: str, query: ResourceMapQuery, store: TileStore | None
    ) -> ChartSpec:
        """A layer from the app's dataset store, framed on countries."""
        files = store_files(query.layer, query.tech, query.cutout)
        focus = windows.focus_for(query.window)
        window = windows.store_window(query.window, focus)
        labelled = query.layer in _LABELLED_STORE_LAYERS and query.window is not None
        within = focus.coast_reach(_PLACE_REACH) if labelled else None
        context = (
            osm.context_for(window, store, labelled=labelled, within=within)
            if store is not None
            else None
        )
        zoom = context.zoom if context is not None else osm.zoom_for(window)
        drawn = _store_overlay(query, files, window, zoom, focus)
        notes = [
            *drawn.notes,
            (
                f"{files.dataset} {files.version} from the app's dataset store, "
                f"focused on {focus.label}"
            ),
        ]
        return self._finish(
            form,
            _Drawn(drawn.overlays, notes, drawn.carriers, drawn.data),
            layers=[],
            ground=windows.store_ground(window, focus, context=context is not None),
            window=window,
            context=context,
            store=store,
            unit=None,
            shaded=False,
        )

    def _finish(  # noqa: PLR0913 - one keyword per piece of the map
        self,
        form: str,
        drawn_layer: _Drawn,
        *,
        layers: list[Layer],
        ground: Ground,
        window: Window,
        context: Any,
        store: TileStore | None,
        unit: str | None,
        shaded: bool,
    ) -> ChartSpec:
        drawn, maps = polygons(
            layers,
            ground,
            window,
            unit=unit,
            shaded=shaded,
            context=context,
            overlays=drawn_layer.overlays,
        )
        notes = list(drawn_layer.notes)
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
            carriers=drawn_layer.carriers,
            data=drawn_layer.data,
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
                        feature(str(n), g)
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
                feature(str(n), g)
                for n, g in zip(frame["name"], frame["geometry"], strict=True)
            ],
            values=[None if pd.isna(v) else float(v) for v in frame["value"]],
        )


def _check_by(query: ResourceMapQuery) -> None:
    if query.by == "region" and query.layer not in ("capacity_factor", "potential"):
        msg = f"by=region applies to capacity_factor, not to {query.layer}"
        raise ChartRenderError(msg)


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
    regions = read_shapes(regions_path).geometry.to_numpy()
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


def _gw(mw: float) -> str:
    gw = mw / 1000
    return f"{gw:,.1f} GW" if gw < 100 else f"{gw:,.0f} GW"  # noqa: PLR2004


def _gw_label(gw: float) -> str:
    return f"{gw:.1f}" if gw < 10 else f"{gw:.0f}"  # noqa: PLR2004


def _by_region(
    files: LayerFiles, tech: str, window: Window, zoom: int, *, potential: bool
) -> _Drawn:
    """The model regions filled by the capacity factor or the potential the
    run's profiles give them."""
    offshore = cells.offshore(tech)
    path = files.offshore_regions if offshore else files.onshore_regions
    shapes = model_regions(path, window)
    if not shapes:
        msg = "no model region lies inside the window"
        raise ChartRenderError(msg)
    techs = techs_of(tech)
    paths = [
        files.data,
        *(
            files.extra[f"profile:{t}"]
            for t in techs[1:]
            if f"profile:{t}" in files.extra
        ),
    ]
    values, years = region_values(paths)
    areas = region_areas(path)
    name = _tech_name(tech)
    regions: list[Region] = []
    rows: list[list[Any]] = []
    for bus, geometry in shapes.items():
        title = region_title(bus)
        row = values.loc[bus] if bus in values.index else None
        if row is None or float(row["potential_mw"]) <= 0:
            tip = f"{title}: not in the model, too little {name} for the run's minimums"
            regions.append(Region(bus, geometry, None, tip))
            rows.append([bus, bus[:2], None, None])
            continue
        cf, mw = float(row["cf"]), float(row["potential_mw"])
        shore = f", {float(row['distance_km']):.0f} km from shore" if offshore else ""
        if potential:
            density = mw / max(areas.get(bus, 0.0), 1e-9)
            where = "of its sea" if offshore else "of the region"
            tip = (
                f"{title}: {_gw(mw)} could be built, "
                f"{density:.1f} MW per km² {where}{shore}"
            )
            regions.append(Region(bus, geometry, mw / 1000, tip, _gw_label(mw / 1000)))
        else:
            tip = f"{title}: {cf:.1f}% capacity factor, {_gw(mw)} could be built{shore}"
            regions.append(Region(bus, geometry, cf, tip, f"{cf:.0f}"))
        rows.append([bus, bus[:2], round(cf, 2), round(mw / 1000, 2)])
    drawn = [r.value for r in regions if r.value is not None]
    left_out = len(regions) - len(drawn)
    if not drawn:
        msg = f"no model region in the window has {name} potential in the model"
        raise ChartRenderError(msg)
    if potential:
        bands = Bands(
            edges=cells.quantile_bands(drawn),
            ramp=_RAMPS[tech],
            unit=" GW",
            missing=_NOT_IN_MODEL if left_out else None,
            title="Potential",
        )
        total = sum(drawn)
        notes = [
            f"{len(drawn)} model regions, {name}: {_gw(total * 1000)} could be built"
        ]
    else:
        bands = Bands(
            edges=cells.bands(drawn),
            ramp=_RAMPS[tech],
            missing=_NOT_IN_MODEL if left_out else None,
            title="Capacity factor",
        )
        notes = [
            (
                f"{len(drawn)} model regions, {name}: "
                f"{min(drawn):.0f}-{max(drawn):.0f}% capacity factor"
            )
        ]
    if left_out:
        notes.append(f"{left_out} regions are not in the model for {name}")
    if years > 1:
        notes.append(
            f"the profiles hold {years} turbine or panel models; the last is drawn"
        )
    notes.append("values print where a region has room")
    overlay = Choropleth(
        name=f"{'potential' if potential else 'capacity factor'}, {name}",
        regions=regions,
        bands=bands,
        seam=_SEAM_AT[max((z for z in _SEAM_AT if z <= zoom), default=5)],
    )
    return _Drawn(
        (overlay,),
        notes,
        {},
        ChartData(
            columns=["region", "country", "capacity_factor", "potential_gw"], rows=rows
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
    regions = read_shapes(regions_path).geometry.to_numpy()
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


def _plant_overlays(
    path: Path,
    window: Window,
    zoom: int,
    countries: set[str] | None = None,
    *,
    query: str | None = None,
    framed: bool = False,
) -> _Drawn:
    found = plants.survey(path, window, zoom, countries, query, framed=framed)
    groups = found.groups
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
        cell_km = plants.cell_km(zoom, framed=framed)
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
    if found.left_out_mw >= _NOTED_MW:
        notes.append(
            f"the workflow's powerplants_filter leaves out "
            f"{found.left_out_mw / 1000:,.1f} GW retired or not yet in service"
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
    return _grid_drawn(groups, substations, n_buses, _GRID_LABELS)


def _grid_drawn(
    groups: list[GridLines],
    substations: Substations | None,
    n_buses: int,
    labels: dict[str, str],
) -> _Drawn:
    overlays: list[Overlay] = [
        Strokes(
            role=g.role,
            items=[(line.coords, line.width, line.tip) for line in g.lines],
            dashed=g.dashed,
        )
        for g in groups
    ]
    carriers: dict[str, CarrierStyle] = {}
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
        notes.append(f"{n_buses} substations in the grid, drawn at region scale")
    return _Drawn(
        tuple(overlays),
        notes,
        carriers,
        ChartData(columns=["role", "count", "km", "capacity"], rows=rows),
    )


def _overlay_layer(
    query: ResourceMapQuery, files: LayerFiles, window: Window, zoom: int
) -> _Drawn:
    if query.layer == "potential" or (
        query.layer == "capacity_factor" and query.by == "region"
    ):
        return _by_region(
            files, query.tech, window, zoom, potential=query.layer == "potential"
        )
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


def _share(value: float) -> str:
    """A share in percent, one decimal below ten so a small one reads."""
    return f"{value:.1f}%" if value < 10 else f"{value:.0f}%"  # noqa: PLR2004


def _built_up(files: StoreFiles, window: Window, focus: windows.Focus) -> _Drawn:
    def keep(lons: Any, lats: Any) -> Any:
        return focus.on_land(lons, lats, buffer=_ONSHORE_SLACK)

    image = landcover_image(
        files.data, window, _CORINE_ROLES, keep if focus.codes else None
    )
    raster = image.raster
    overlay = Raster(
        raster.light,
        raster.dark,
        raster.west,
        raster.south,
        raster.east,
        raster.north,
        legend=tuple((role.label, role.role, None) for role in _CORINE_ROLES),
    )
    shares = ", ".join(
        f"{role.label.split(' (')[0].lower()} {_share(image.shares[role.role] * 100)}"
        for role in _CORINE_ROLES
    )
    keyed = {
        role.label: CarrierStyle(color=role.light, nice_name=role.label)
        for role in _CORINE_ROLES
    }
    return _Drawn(
        (overlay,),
        [
            (
                f"CORINE land cover of the cells in view: {shares}; the land "
                "pypsa-eur keeps wind turbines a distance from"
            ),
            f"image {raster.columns} by {raster.rows} px",
        ],
        keyed,
        ChartData(
            columns=["role", "share"],
            rows=[[role.role, image.shares[role.role]] for role in _CORINE_ROLES],
        ),
    )


def _land_cover(
    files: StoreFiles, tech: str, window: Window, focus: windows.Focus
) -> _Drawn:
    """The CORINE land cover in groups, the classes `tech` may not use faded
    and striped, and the ring it keeps from built-up land washed grey."""
    rule = files.land_rule
    if rule is None:  # pragma: no cover - store_files refuses it first
        msg = f"{_tech_name(tech)} has no land-cover rule"
        raise ChartRenderError(msg)
    name = _tech_name(tech)

    def keep(lons: Any, lats: Any) -> Any:
        return focus.on_land(lons, lats, buffer=_ONSHORE_SLACK)

    ruled = ruled_land_image(
        files.data,
        window,
        _LAND_GROUPS,
        rule,
        _LAND_INKS,
        keep if focus.codes else None,
    )
    raster, shares = ruled.raster, ruled.shares
    shown = [g for g in _LAND_GROUPS if shares.roles[g.role] >= _LEGEND_MIN_SHARE]
    excluded_label = f"Excluded for {name} (land type)"
    ring_label = (
        f"Excluded for {name} (within {rule.distance / 1000:g} km of built-up land)"
    )
    ringed = ruled.ring_drawn and shares.ring > 0
    legend = [
        *((g.label, g.role, None) for g in shown),
        (excluded_label, "lcExcluded", _HATCH_ICON),
        *([(ring_label, "lcRing", None)] if ringed else []),
    ]
    overlay = Raster(
        raster.light,
        raster.dark,
        raster.west,
        raster.south,
        raster.east,
        raster.north,
        legend=tuple(legend),
    )
    keyed = {g.label: CarrierStyle(color=g.light, nice_name=g.label) for g in shown}
    keyed[excluded_label] = CarrierStyle(
        color=_LAND_INKS["light"]["excluded"], nice_name=excluded_label
    )
    if ringed:
        keyed[ring_label] = CarrierStyle(
            color=_LAND_INKS["light"]["ring"], nice_name=ring_label
        )
    where = focus.label if focus.codes else "the window"
    opening = (
        f"CORINE land cover leaves {_share(shares.open * 100)} of {where}'s land "
        f"open to {name}: {_share(shares.excluded * 100)} is of a class it may "
        "not use"
    )
    if ringed:
        opening += (
            f", {_share(shares.ring * 100)} lies within "
            f"{rule.distance / 1000:g} km of built-up land"
        )
    notes = [
        opening,
        (
            "before Natura 2000 and the run's other exclusions; a run's land "
            "availability map shows the final grid"
        ),
    ]
    if rule.distance > 0 and not ruled.ring_drawn:
        notes.append(
            f"the {rule.distance / 1000:g} km ring around built-up land is "
            "narrower than a pixel at this scale and not drawn"
        )
    notes.append(f"image {raster.columns} by {raster.rows} px")
    excluded_codes = frozenset(range(1, 44)) - rule.allowed
    return _Drawn(
        (overlay,),
        notes,
        keyed,
        ChartData(
            columns=["group", "share", "excluded"],
            rows=[
                *(
                    [g.role, shares.roles[g.role], bool(g.codes <= excluded_codes)]
                    for g in _LAND_GROUPS
                ),
                ["open", shares.open, False],
                ["excluded", shares.excluded, True],
                ["ring", shares.ring, True],
            ],
        ),
    )


def _people(count: float) -> str:
    """A head count as a tooltip reads it: millions from one million on."""
    if count >= 1e6:  # noqa: PLR2004
        return f"{count / 1e6:.1f} million people"
    return f"{round(count, -3):,.0f} people"


def _density(value: float) -> str:
    return f"{value:,.0f}" if value >= 10 else f"{value:.1f}"  # noqa: PLR2004


def _population(
    files: StoreFiles, window: Window, zoom: int, focus: windows.Focus
) -> _Drawn:
    """The NUTS3 regions filled by their people per km², the weights the
    model splits each country's demand onto its regions by."""
    frame = read_shapes(files.data)
    if focus.codes:
        frame = frame[frame["country"].isin(focus.codes)]
    fitted, _ = fit(frame.geometry.to_numpy(), window)
    frame = frame.assign(geometry=fitted).dropna(subset=["geometry"])
    if frame.empty:
        msg = "no NUTS3 region lies inside the window"
        raise ChartRenderError(msg)
    totals = frame.groupby("country")["pop"].sum()
    regions: list[Region] = []
    rows: list[list[Any]] = []
    for row in frame.itertuples(index=False):
        title = f"{row.name} ({row.id})"
        pop, area = row.pop, float(row.area_km2)
        if pd.isna(pop) or area <= 0:
            regions.append(Region(row.id, row.geometry, None, f"{title}: no figure"))
            rows.append([row.id, row.country, row.name, None, round(area, 1), None])
            continue
        density = float(pop) / area
        country = COUNTRY_NAMES.get(row.country, row.country)
        share = float(pop) / float(totals[row.country]) * 100
        tip = (
            f"{title}: {_people(float(pop))}, {_density(density)} per km², "
            f"{_share(share)} of {country}"
        )
        regions.append(Region(row.id, row.geometry, density, tip))
        rows.append(
            [
                row.id,
                row.country,
                row.name,
                int(pop),
                round(area, 1),
                round(density, 1),
            ]
        )
    drawn = [r.value for r in regions if r.value is not None]
    if not drawn:
        msg = "no NUTS3 region in the window has a population figure"
        raise ChartRenderError(msg)
    left_out = len(regions) - len(drawn)
    overlay = Choropleth(
        name="people per km²",
        regions=regions,
        bands=Bands(
            edges=cells.quantile_bands(drawn),
            ramp="population",
            unit="",
            missing=_NO_FIGURE if left_out else None,
            title="People per km²",
        ),
        seam=_SEAM_AT[max((z for z in _SEAM_AT if z <= zoom), default=5)],
        opacity=_POPULATION_OPACITY,
    )
    people = float(totals.sum())
    # build_nuts3_shapes' own regions where NUTS has none
    others = [c for c in _ADM1_COUNTRIES if c in totals.index]
    source = "JRC ARDECO"
    if others:
        source += f"; OSM regions with WorldPop for {', '.join(others)}"
    notes = [
        (
            f"{len(regions)} NUTS3 regions, {people / 1e6:,.1f} million people in "
            f"{_POP_YEAR} ({source})"
        )
    ]
    if left_out:
        notes.append(f"{left_out} regions have no population figure")
    key = files.distribution_key
    if key and "population" in key and "gdp" in key:
        notes.append(
            "the model splits each country's electricity demand onto its "
            f"regions {key['population'] * 100:.0f}% by population, "
            f"{key['gdp'] * 100:.0f}% by GDP"
        )
    return _Drawn(
        (overlay,),
        notes,
        {},
        ChartData(
            columns=[
                "region",
                "country",
                "name",
                "population",
                "area_km2",
                "people_per_km2",
            ],
            rows=rows,
        ),
    )


def _cell_capacity_factor(
    files: StoreFiles, tech: str, window: Window, zoom: int, focus: windows.Focus
) -> _Drawn:
    kind = store_tech(tech)
    name = _tech_name(kind)
    if cells.offshore(kind):

        def keep(lons: Any, lats: Any) -> Any:
            return focus.at_sea(lons, lats, reach=_OFFSHORE_REACH)

    else:

        def keep(lons: Any, lats: Any) -> Any:
            # No slack: a cell centred at sea carries the sea's wind and
            # would top the onshore scale.
            return focus.on_land(lons, lats)

    grid_cells = cells.plain_cells(files.data, window, keep)
    dark = 0
    if kind.startswith("solar"):
        # A cell outside the SARAH-3 disk (north of 65°N, the far north-east)
        # holds no irradiance and reads 0%: blank, not the bottom band.
        lit = [c for c in grid_cells.items if c[2] > 0]
        dark = len(grid_cells.items) - len(lit)
        if not lit:
            msg = "the cutout holds no irradiance for the focus"
            raise ChartRenderError(msg)
        grid_cells = cells.CellGrid(grid_cells.size, lit)
    values = [v for _, _, v, _ in grid_cells.items]
    items = [
        (lon, lat, value, False, f"{value:.1f}% capacity factor, {name}")
        for lon, lat, value, _ in grid_cells.items
    ]
    overlay = Cells(
        name=f"capacity factor, {name}",
        size=grid_cells.size,
        items=items,
        bands=Bands(
            edges=cells.bands(values), ramp=_RAMPS[kind], title="Capacity factor"
        ),
        label=zoom >= _REGION_ZOOM,
        border=_cell_border(zoom),
    )
    notes = [
        (
            f"{len(values)} weather cells of {grid_cells.size:g}° from the "
            f"{files.version} cutout, {name}: "
            f"{min(values):.0f}-{max(values):.0f}% capacity factor"
        ),
        "before any land is excluded: the resource, not what the model may build",
    ]
    if kind != tech:
        notes.append(f"{_tech_name(tech)} drawn as {name}, its bottom-fixed turbine")
    if dark:
        notes.append(
            f"{dark} cells left blank: outside the SARAH-3 irradiance the cutout "
            "reads (north of 65°N and the far north-east)"
        )
    if zoom < _REGION_ZOOM:
        notes.append("values print on the cells at region scale")
    return _Drawn(
        (overlay,),
        notes,
        {},
        ChartData(
            columns=["lon", "lat", "capacity_factor"],
            rows=[[lon, lat, v] for lon, lat, v, _ in grid_cells.items],
        ),
    )


def _industry_sites(
    files: StoreFiles, window: Window, zoom: int, focus: windows.Focus
) -> _Drawn:
    """The industrial sites coloured by sector, circle area in proportion to
    their CO2."""
    found = industry.survey(
        files.data, window, zoom, focus.codes, files.extra.get("left_out")
    )
    overlays: tuple[Overlay, ...] = tuple(
        Points(
            name=g.sector,
            items=[(p.lon, p.lat, p.size, p.tip) for p in g.points],
            color_key=color_key(_SECTOR_DIMENSION, g.sector),
            opacity=0.85,
            border=0.8 if zoom >= _REGION_ZOOM else 0.5,
            # under the towns: a site sits in or next to one, and a circle
            # over its name would hide the very place it is read against
            over=True,
        )
        for g in found.groups
    )
    overlays = (*overlays, SizeKey("CO2 per site", found.key))
    carriers = {g.sector: industry.SECTOR_STYLES[g.sector] for g in found.groups}
    drawn = sum(len(g.points) for g in found.groups)
    floor = industry.min_kt(zoom)
    notes = [
        (
            f"{found.sites} industrial sites, {industry.co2_label(found.co2_t)} CO2 "
            f"in view"
            + (
                f", {drawn} of {floor:g} kt or more drawn"
                if drawn < found.sites
                else ""
            )
            + "; circle area in proportion to CO2"
        )
    ]
    sources = []
    if "EU ETS" in found.years:
        sources.append(f"EU ETS verified emissions of {found.years['EU ETS']}")
    if "NAEI" in found.years:
        sources.append(f"GB from the NAEI point sources of {found.years['NAEI']}")
    if sources:
        notes.append("; ".join(sources))
    power = found.left_out.get("power and heat", 0.0)
    unclassified = found.left_out.get("unclassified combustion", 0.0)
    left = (
        f"power and heat plants left out ({industry.co2_label(power)})"
        if power
        else "power and heat plants left out"
    )
    if unclassified:
        left += (
            f", and {industry.co2_label(unclassified)} of combustion with no "
            "economic activity on record"
        )
    notes.append(left + "; industry is mining and manufacturing (NACE B and C)")
    notes.append(
        "EU ETS sites are placed at their geocoded address (Norway's oil and gas "
        "fields at their platforms); GB sites at their reported grid reference"
    )
    if focus.codes:
        missing = sorted(set(focus.codes) & _NO_INDUSTRY_SOURCE)
        if missing:
            notes.append(f"no site data for {', '.join(missing)}: outside the EU ETS")
    return _Drawn(
        overlays,
        notes,
        carriers,
        ChartData(
            columns=["sector", "co2_mt", "sites"],
            rows=[[g.sector, round(g.co2_t / 1e6, 3), g.sites] for g in found.groups],
        ),
    )


def _dh_areas(
    files: StoreFiles, window: Window, zoom: int, focus: windows.Focus
) -> _Drawn:
    """The district heating areas filled by their heat demand a year, the
    areas the model's urban central heat and its heat sources serve. Not by
    demand per km²: the source draws its areas at a density threshold, so
    nearly all lie at 15-20 GWh/km²."""
    found = heat.dh_survey(files.data, window, focus.codes, heat.min_gwh(zoom))
    shares = heat.heat_shares(files.extra.get("shares"))
    regions: list[Region] = []
    rows: list[list[Any]] = []
    for area in found.areas:
        country = COUNTRY_NAMES.get(area.country, area.country)
        tip = (
            f"{country}, area {area.area_id}: {area.demand_gwh:,.0f} GWh a year "
            f"of heat demand on {area.area_km2:,.1f} km² "
            f"({_density(area.density)} GWh/km²)"
        )
        if area.country in shares:
            tip += (
                f"; district heating meets {shares[area.country]:g}% of "
                f"{country}'s residential heat"
            )
        regions.append(
            Region(
                f"{area.country}-{area.area_id}", area.geometry, area.demand_gwh, tip
            )
        )
        rows.append(
            [
                area.area_id,
                area.country,
                round(area.demand_gwh, 1),
                round(area.area_km2, 2),
                round(area.density, 1),
            ]
        )
    overlay = Choropleth(
        name="heat demand",
        regions=regions,
        bands=Bands(
            edges=cells.quantile_bands([r.value for r in regions if r.value]),
            ramp="heatDensity",
            unit="",
            title="Heat demand, GWh a year",
        ),
        seam=_SEAM_AT[max((z for z in _SEAM_AT if z <= zoom), default=5)],
        opacity=_DH_OPACITY,
    )
    total = sum(found.demand_gwh.values())
    notes = [
        (
            f"{sum(found.count.values()):,} district heating areas, "
            f"{total / 1e3:,.1f} TWh of heat demand a year (Fraunhofer ISI, the "
            "areas the model reads)"
        )
    ]
    count, gwh = found.small
    if count:
        notes.append(
            f"{count:,} areas under {heat.min_gwh(zoom):g} GWh a year "
            f"({gwh / 1e3:,.1f} TWh) not drawn at this scale"
        )
    named = [c for c in found.demand_gwh if c in shares]
    if named and len(named) <= _NAMED_SHARES:
        notes.append(
            "district heating's share of residential heat: "
            + ", ".join(f"{c} {shares[c]:g}%" for c in sorted(named))
        )
    if found.without:
        mode = files.settings.get(
            "sector.district_heating.dh_areas.handle_missing_countries"
        )
        then = _DH_MISSING.get(str(mode), "")
        notes.append(f"no areas for {', '.join(found.without)}{then}")
    buffer = files.settings.get("sector.district_heating.dh_areas.buffer")
    if buffer:
        notes.append(
            f"the model widens each area by {float(buffer):g} m when it looks for "
            "heat sources around it (dh_areas.buffer)"
        )
    return _Drawn(
        (overlay,),
        notes,
        {},
        ChartData(
            columns=["area", "country", "demand_gwh", "area_km2", "gwh_per_km2"],
            rows=rows,
        ),
    )


def _geothermal_temperature(
    files: StoreFiles, depth_km: int, window: Window, zoom: int, focus: windows.Focus
) -> _Drawn:
    """The rock temperature at a depth per cell over the focus land, on the
    scale every depth shares; the note reads against the hydrothermal floor,
    or the EGS floor at the EGS depth."""
    grid = heat.temperature_grid(files.data, depth_km, window, focus.on_land)
    settings = files.settings
    egs = depth_km >= _EGS_DEPTH_KM
    if egs:
        floor = float(
            settings.get("sector.enhanced_geothermal.min_temperature") or _MIN_EGS_C
        )
    else:
        floor = float(
            settings.get("sector.district_heating.geothermal_geology.min_temperature")
            or _MIN_HEAT_C
        )
    items = [
        (lon, lat, value, False, f"{value:.0f} °C at {depth_km} km")
        for lon, lat, value in grid.items
    ]
    values = [v for _, _, v in grid.items]
    overlay = Cells(
        name=f"rock temperature at {depth_km} km",
        size=grid.size,
        items=items,
        bands=Bands(
            edges=list(_TEMP_EDGES),
            ramp="temperature",
            unit=" °C",
            title=f"Temperature at {depth_km} km",
        ),
        label=zoom >= _REGION_ZOOM,
        border=_cell_border(zoom),
    )
    warm = sum(v >= floor for v in values) / len(values) * 100
    notes = [
        (
            f"{len(values):,} cells of {grid.size:g}° at {depth_km} km below "
            f"ground: {min(values):.0f}-{max(values):.0f} °C"
        ),
        (
            f"{warm:.0f}% of the cells reach {floor:g} °C, the least enhanced "
            "geothermal takes the rock at: where its wells can feed power and "
            "industrial process heat (enhanced_geothermal.min_temperature)"
        )
        if egs
        else (
            f"{warm:.0f}% of the cells reach {floor:g} °C, the least the model "
            "takes geothermal heat at without a heat pump "
            "(geothermal_geology.min_temperature)"
        ),
    ]
    limit = settings.get(
        "sector.district_heating.geothermal_geology.hydrothermal_max_depth"
    )
    depths = settings.get("sector.district_heating.geothermal_geology.depths")
    if limit:
        line = (
            f"the model finds hydrothermal aquifers down to {float(limit):g} km "
            "and stimulated (EGS) rock below (hydrothermal_max_depth)"
        )
        if isinstance(depths, list) and depths:
            line += f"; it weighs wells from {min(depths):g} to {max(depths):g} km"
        notes.append(line)
    notes.append(
        "Limberger et al. (2014) temperature model of Europe, regridded from 10 km"
    )
    return _Drawn(
        (overlay,),
        notes,
        {},
        ChartData(
            columns=["lon", "lat", "depth_km", "temperature_c"],
            rows=[[lon, lat, depth_km, value] for lon, lat, value in grid.items],
        ),
    )


def _store_overlay(  # noqa: PLR0911 - one return per layer
    query: ResourceMapQuery,
    files: StoreFiles,
    window: Window,
    zoom: int,
    focus: windows.Focus,
) -> _Drawn:
    if query.layer == "built_up":
        return _built_up(files, window, focus)
    if query.layer == "population":
        return _population(files, window, zoom, focus)
    if query.layer == "land_cover":
        return _land_cover(files, query.tech, window, focus)
    if query.layer == "cell_capacity_factor":
        return _cell_capacity_factor(files, query.tech, window, zoom, focus)
    if query.layer == "industry_sites":
        return _industry_sites(files, window, zoom, focus)
    if query.layer == "dh_areas":
        return _dh_areas(files, window, zoom, focus)
    if query.layer == "geothermal_temperature":
        return _geothermal_temperature(files, query.depth_km, window, zoom, focus)
    if query.layer == "existing_plants":
        return _plant_overlays(
            files.data,
            window,
            zoom,
            plants.plant_countries(focus.codes),
            query=files.query,
            # a framed country map sums its wind and solar even at continent
            # scale; the whole of Europe would be thousands of cells
            framed=query.window is not None,
        )
    groups, substations, n_buses = existing_grid(
        files, window, zoom, focus.codes and set(focus.codes)
    )
    return _grid_drawn(groups, substations, n_buses, _PREBUILT_LABELS)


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
            "potential",
            "built_up",
            "cell_capacity_factor",
            "existing_plants",
            "existing_grid",
            "population",
            "land_cover",
            "industry_sites",
            "dh_areas",
            "geothermal_temperature",
        ],
    )
    parser.add_argument("--by", default="cell", choices=["cell", "region"])
    parser.add_argument("--tech", default="onwind")
    parser.add_argument("--region", help="a country code or model region name")
    parser.add_argument("--countries", nargs="+", help="frame these country codes")
    parser.add_argument("--cutout", help="cell_capacity_factor: the weather cutout")
    parser.add_argument(
        "--depth",
        type=int,
        default=3,
        choices=[2, 3, 5],
        help="geothermal_temperature: the depth in km",
    )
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
    elif args.countries:
        window = {"countries": args.countries}
    elif args.region:
        window = {"region": args.region}
    query = ResourceMapQuery(
        layer=args.layer,
        tech=args.tech,
        run=args.run,
        window=window,
        regions=args.regions,
        by=args.by,
        cutout=args.cutout,
        depth_km=args.depth,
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
