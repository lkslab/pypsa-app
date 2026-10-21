"""The resource map: one input layer of a run drawn on its land outline.

The deterministic script behind `::chart{source=resource_map ...}`: given the
run's files and a query (layer, window, regions) it clips and simplifies the
polygons to the window, so the same layer reads at the whole model and inside
one region, and hands them to `compilers/polygons.py`. Run as a module it
writes a gallery doc, so the look can be checked without the app.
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
    Ground,
    Layer,
    Window,
    polygons,
)
from pypsa_app.backend.services.charts.inputs import osm
from pypsa_app.backend.services.charts.inputs.files import LayerFiles, layer_files
from pypsa_app.backend.services.charts.spec import ChartRenderError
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
        return layer_files(workdir, query.run, query.layer).all()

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
        files = layer_files(workdir, query.run, query.layer)
        raw = _read(files.data)
        sites = _co2_sites(raw) if query.layer == "co2_storage" else _salt_sites(raw)
        window = _window(query, files)
        fitted, _ = _fit(sites.frame["geometry"].to_numpy(), window)
        frame = sites.frame.assign(geometry=fitted)
        outside = int(frame["geometry"].isna().sum())
        frame = frame[frame["geometry"].notna()].reset_index(drop=True)
        if frame.empty:
            msg = "no polygon of this layer lies inside the window"
            raise ChartRenderError(msg)
        shaded = query.layer == "salt_caverns"
        layers = [self._shaded_layer(frame)] if shaded else self._kind_layers(frame)
        outline = _outline(files.country_shapes, window)
        regions = (
            [
                *_outline(files.onshore_regions, window),
                *_outline(files.offshore_regions, window),
            ]
            if query.regions
            else None
        )
        context = osm.context_for(window, store) if store is not None else None
        ground = Ground(
            outline,
            regions,
            backdrop=None if context else _backdrop(window, files.country_shapes),
        )
        drawn, maps = polygons(
            layers, ground, window, unit=sites.unit, shaded=shaded, context=context
        )
        notes = [f"{len(frame)} polygons drawn"]
        if context is not None:
            notes.append(f"map context: OSM z{context.zoom}, {context.tiles} tiles")
        elif store is not None:
            notes.append(OFFLINE_NOTE)
        if outside:
            notes.append(f"{outside} polygons of the layer lie outside the window")
        if not shaded:
            hollow = int((frame["kind"] == _NOT_COUNTED).sum())
            if hollow:
                notes.append(
                    f"{hollow} sites have no conservative estimate, so the run "
                    "reads nothing there; drawn hollow"
                )
        return ChartSpec(
            source=self.name,
            form=form,
            option=drawn.option,
            height=drawn.height,
            maps=maps,
            unit=sites.unit,
            notes=notes,
            carriers={} if shaded else dict(_CO2_STYLES),
            data=ChartData(
                columns=["name", "kind", "value"],
                rows=[
                    [str(n), str(k), None if pd.isna(v) else float(v)]
                    for n, k, v in zip(
                        frame["name"], frame["kind"], frame["value"], strict=True
                    )
                ],
            ),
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


SOURCE = ResourceMapSource()


def main(argv: list[str] | None = None) -> None:
    """Write one gallery doc (`{case, source, form, networks, spec}`) for a layer."""
    parser = argparse.ArgumentParser(description=main.__doc__)
    parser.add_argument("--workdir", required=True, type=Path)
    parser.add_argument("--run", default="")
    parser.add_argument(
        "--layer", required=True, choices=["co2_storage", "salt_caverns"]
    )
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
        layer=args.layer, run=args.run, window=window, regions=args.regions
    )
    tiles: TileStore | _Default | None = _DEFAULT
    if args.no_context:
        tiles = None
    elif args.tiles:
        tiles = osm.DiskTileStore(args.tiles, settings.osm_tiles_url)
    spec = SOURCE.render("map", query, args.workdir, tiles=tiles)
    case = args.case or f"resource-map-{args.layer}"
    doc: dict[str, Any] = {
        "case": case,
        "source": SOURCE.name,
        "form": "map",
        "networks": [],
        "spec": spec.model_dump(mode="json"),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(doc))
    payload = len(json.dumps(spec.maps))
    sys.stdout.write(
        f"{case}: {spec.height}px, maps {payload / 1e6:.2f} MB, notes {spec.notes}\n"
    )


if __name__ == "__main__":
    main()
