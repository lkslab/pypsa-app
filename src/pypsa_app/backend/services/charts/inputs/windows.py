"""Windows and ground for the input maps that need no run.

The store-backed layers (land cover, the capacity factor per weather cell, the
existing plants and grid) are Europe-wide files, so their maps frame on
countries, not on a run's shapes: the bundled Natural Earth countries, clipped
to the extent of the fork's weather cutouts (France's overseas departments
and Svalbard fall away). A country list (the study's settled `countries`)
frames on those countries and focuses the data on them; a bbox frames itself
and keeps everything in it; no window frames the fork's default country list.
"""

from __future__ import annotations

import math
from functools import cache
from typing import TYPE_CHECKING, Any, Final

import shapely

from pypsa_app.backend.schemas.charts import WindowBox, WindowCountries, WindowRegion
from pypsa_app.backend.services.charts.compilers.geo import world_countries
from pypsa_app.backend.services.charts.compilers.polygons import Ground, Window
from pypsa_app.backend.services.charts.inputs.shapes import fitted_features
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from collections.abc import Sequence

__all__ = [
    "EUROPE",
    "EXTENT",
    "Focus",
    "focus_for",
    "store_ground",
    "store_window",
    "table_countries",
]

# The fork's default `countries` (config.default.yaml, checked by a test
# against the submodule): what a map without a window frames.
EUROPE: Final = (
    "AL", "AT", "BA", "BE", "BG", "CH", "CZ", "DE", "DK", "EE", "ES", "FI",
    "FR", "GB", "GR", "HR", "HU", "IE", "IT", "LT", "LU", "LV", "ME", "MK",
    "NL", "NO", "PL", "PT", "RO", "RS", "SE", "SI", "SK", "XK",
)  # fmt: skip
# The fork's weather cutouts span x -12..42, y 33..72 (atlite.cutouts): no
# input reaches beyond.
EXTENT: Final = shapely.box(-12.0, 33.0, 42.0, 72.0)
_PAD_SHARE = 0.05
_PAD_MIN = 0.05
# The bundled 110 m outline is land beyond the focus only on windows this
# wide (degrees); closer in its coarse edges mislead.
_BACKDROP_MIN_WIDTH = 15.0


@cache
def _countries() -> dict[str, Any]:
    """Every Natural Earth country inside the cutout extent, by ISO code."""
    clipped: dict[str, Any] = {}
    for iso, _name, geometry in world_countries():
        if iso is None:
            continue
        part = shapely.intersection(shapely.make_valid(geometry), EXTENT)
        if not part.is_empty:
            clipped[iso] = part
    return clipped


@cache
def _land() -> Any:
    return shapely.union_all(list(_countries().values()))


class Focus:
    """The countries a store-backed map is about, or none (a bbox): their
    codes, their union, and tests for points on their land or near their
    coast."""

    def __init__(self, codes: Sequence[str] | None) -> None:
        self.codes: tuple[str, ...] | None = tuple(codes) if codes else None
        if self.codes is None:
            self.geometry = None
            return
        known = _countries()
        unknown = [c for c in self.codes if c not in known]
        if unknown:
            msg = (
                f"no country {', '.join(unknown)} on the map; countries are "
                "ISO codes such as DE, ES, NO"
            )
            raise ChartRenderError(msg)
        self.geometry = shapely.union_all([known[c] for c in self.codes])

    @property
    def label(self) -> str:
        if self.codes is None:
            return "the window"
        if self.codes == EUROPE:
            return "Europe"
        return ", ".join(self.codes)

    def on_land(self, lons: Any, lats: Any, *, buffer: float = 0.0) -> Any:
        """Which points lie on the focus land (any land without a focus)."""
        area = self.geometry if self.geometry is not None else _land()
        if buffer:
            area = shapely.buffer(area, buffer)
        shapely.prepare(area)
        return shapely.contains_xy(area, lons, lats)

    def coast_reach(self, reach: float) -> Any:
        """The focus land and the sea within `reach` degrees of its coast, never
        another country's land; None without a focus."""
        if self.geometry is None:
            return None
        others = _land().difference(self.geometry)
        return shapely.buffer(self.geometry, reach).difference(others)

    def at_sea(self, lons: Any, lats: Any, *, reach: float) -> Any:
        """Which points lie off every coast and, with a focus, within `reach`
        degrees of the focus coast."""
        land = _land()
        shapely.prepare(land)
        sea = ~shapely.contains_xy(land, lons, lats)
        if self.geometry is None:
            return sea
        near = shapely.buffer(self.geometry, reach)
        shapely.prepare(near)
        return sea & shapely.contains_xy(near, lons, lats)


def focus_for(window: WindowBox | WindowRegion | WindowCountries | None) -> Focus:
    """The focus a store-backed map's window names: a country list, one
    country, nothing for a bbox, the fork's default countries for none."""
    if isinstance(window, WindowCountries):
        return Focus([c.upper() for c in window.countries])
    if isinstance(window, WindowRegion):
        return Focus([window.region.upper()])
    if isinstance(window, WindowBox):
        return Focus(None)
    return Focus(EUROPE)


def table_countries(
    window: WindowBox | WindowRegion | WindowCountries | None,
) -> tuple[tuple[str, ...], str]:
    """The countries a country table sums for a window, and their label: the
    focus countries, or for a bbox every country it touches."""
    focus = focus_for(window)
    if focus.codes is not None:
        return focus.codes, focus.label
    assert isinstance(window, WindowBox)  # noqa: S101 - the one window without codes
    box = shapely.box(*window.bbox)
    codes = tuple(
        sorted(c for c, g in _countries().items() if shapely.intersects(g, box))
    )
    if not codes:
        msg = "the bbox touches no country"
        raise ChartRenderError(msg)
    return codes, ", ".join(codes)


def store_window(
    window: WindowBox | WindowRegion | WindowCountries | None, focus: Focus
) -> Window:
    """The padded window a store-backed map frames."""
    if isinstance(window, WindowBox):
        west, south, east, north = window.bbox
        if not (west < east and south < north):
            msg = (
                "window.bbox must be [west, south, east, north] with "
                "west < east and south < north"
            )
            raise ChartRenderError(msg)
    else:
        assert focus.geometry is not None  # noqa: S101 - every other window has one
        west, south, east, north = (float(v) for v in shapely.bounds(focus.geometry))
        if not all(math.isfinite(v) for v in (west, south, east, north)):
            msg = "the countries have no extent to frame"
            raise ChartRenderError(msg)
    pad_lon = max(_PAD_MIN, (east - west) * _PAD_SHARE)
    pad_lat = max(_PAD_MIN, (north - south) * _PAD_SHARE)
    return Window(west - pad_lon, south - pad_lat, east + pad_lon, north + pad_lat)


def store_ground(window: Window, focus: Focus, *, context: bool) -> Ground:
    """The focus countries as the outline (every country in the window for a
    bbox), the rest of Europe as the backdrop on a continent-wide window
    without a map context."""
    countries = _countries()
    chosen = focus.codes if focus.codes is not None else tuple(countries)
    outline = fitted_features(chosen, [countries[c] for c in chosen], window)
    backdrop = None
    if not context and window.width >= _BACKDROP_MIN_WIDTH and focus.codes is not None:
        others = [c for c in countries if c not in focus.codes]
        backdrop = fitted_features(others, [countries[c] for c in others], window)
    return Ground(outline, None, backdrop=backdrop)
