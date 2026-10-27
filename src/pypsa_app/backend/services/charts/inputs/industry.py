"""Today's industrial sites, from the app's dataset store.

`industrial_sites.csv` is the fork's `build_industrial_sites` output: every
mining and manufacturing site of the EU ETS with its verified emissions of the
latest year (power and heat plants left out), the GB sites of the NAEI point
sources, a sector per site and a position. Its companion
`industrial_sites_left_out.csv` sums per country what the build left out and
why. The map colours the sites by sector and sizes each circle by CO2 (area in
proportion), and cuts the smallest sites at continent scale.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

import pandas as pd

from pypsa_app.backend.schemas.charts import CarrierStyle
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from collections.abc import Collection
    from pathlib import Path

    from pypsa_app.backend.services.charts.compilers.polygons import Window

__all__ = [
    "SECTOR_STYLES",
    "IndustrySurvey",
    "SectorGroup",
    "SitePoint",
    "diameter",
    "min_kt",
    "survey",
]

# The build's sectors in the house categorical order (adjacent pairs pass the
# colour-vision checks); Other industry takes the neutral grey.
SECTOR_STYLES: Final[dict[str, CarrierStyle]] = {
    "Iron and steel": CarrierStyle(color="#2563a6", nice_name="Iron and steel"),
    "Cement and lime": CarrierStyle(color="#e8772f", nice_name="Cement and lime"),
    "Chemicals": CarrierStyle(color="#1f9a7a", nice_name="Chemicals"),
    "Refining": CarrierStyle(color="#7d5bb3", nice_name="Refining"),
    "Glass, ceramics and other minerals": CarrierStyle(
        color="#d9a92e", nice_name="Glass, ceramics, minerals"
    ),
    "Non-ferrous metals": CarrierStyle(color="#c0392b", nice_name="Non-ferrous metals"),
    "Pulp and paper": CarrierStyle(color="#0e8aa8", nice_name="Pulp and paper"),
    "Food and drink": CarrierStyle(color="#8a8f00", nice_name="Food and drink"),
    "Oil and gas extraction": CarrierStyle(
        color="#b0409a", nice_name="Oil and gas extraction"
    ),
    "Other industry": CarrierStyle(color="#8e8e8e", nice_name="Other industry"),
}
_OTHER = "Other industry"
_COLUMNS = ["site_id", "name", "country", "lat", "lon", "sector", "co2_t", "year"]
# Per context zoom: the smallest site drawn (kt CO2) and the circle radius
# r = a + b * sqrt(kt) in px.
_MIN_KT: Final[dict[int, float]] = {5: 50.0, 7: 20.0, 9: 0.0}
_RADIUS: Final[dict[int, tuple[float, float]]] = {
    5: (0.5, 0.12),
    7: (1.2, 0.2),
    9: (2.2, 0.35),
}
_MIN_RADIUS = 1.5
# The size key's amounts (t CO2) come off this 1-2-5 ladder: the largest at or
# under the biggest site drawn, then a tenth and a hundredth of it.
_KEY_LADDER: Final = tuple(m * 10**e for e in range(3, 8) for m in (1, 2, 5))
_SOURCES: Final = {"eu_ets": "EU ETS", "uk_naei": "NAEI"}


@dataclass(frozen=True)
class SitePoint:
    lon: float
    lat: float
    size: float  # the circle's diameter in px
    tip: str


@dataclass(frozen=True)
class SectorGroup:
    """One legend entry: a sector's sites drawn, and its whole CO2 in view."""

    sector: str
    points: list[SitePoint]
    co2_t: float
    sites: int


@dataclass(frozen=True)
class IndustrySurvey:
    """The sectors a map draws (the smallest first), what the window holds, and
    what the build left out of the window's countries."""

    groups: list[SectorGroup]
    co2_t: float
    sites: int
    years: dict[str, int]
    """The emissions year per source: `{"EU ETS": 2025, "NAEI": 2024}`."""
    left_out: dict[str, float]
    """Tonnes the build left out of the countries, by reason; none for a
    window that is no country list."""
    countries: set[str]
    key: list[tuple[str, float]]
    """The size key: `(label, diameter_px)` each, the largest first."""


def _at[T](zoom: int, table: dict[int, T]) -> T:
    return table[max((z for z in table if z <= zoom), default=min(table))]


def min_kt(zoom: int) -> float:
    """The smallest site drawn at `zoom`, in kt CO2."""
    return _at(zoom, _MIN_KT)


def co2_label(tonnes: float) -> str:
    """`1.2 Mt` or `350 kt` CO2."""
    if tonnes >= 1e6:  # noqa: PLR2004
        return f"{tonnes / 1e6:,.1f} Mt"
    return f"{tonnes / 1e3:,.0f} kt"


def diameter(tonnes: float, zoom: int) -> float:
    """A site's circle diameter in px at `zoom`."""
    a, b = _at(zoom, _RADIUS)
    return round(2 * max(a + b * math.sqrt(tonnes / 1e3), _MIN_RADIUS), 2)


def _key_label(tonnes: float) -> str:
    if tonnes >= 1e6:  # noqa: PLR2004
        return f"{tonnes / 1e6:g} Mt"
    return f"{tonnes / 1e3:g} kt"


def _size_key(drawn: pd.Series, zoom: int, floor: float) -> list[tuple[str, float]]:
    """Up to three reference sites a decade apart, down to the zoom's floor or
    the smallest site drawn."""
    largest, smallest = float(drawn.max()), min(float(drawn.min()), floor)
    top = max((t for t in _KEY_LADDER if t <= largest), default=_KEY_LADDER[0])
    amounts = [t for t in (top, top / 10, top / 100) if t >= smallest] or [top]
    return [(_key_label(t), diameter(t, zoom)) for t in amounts]


def _read(path: Path) -> pd.DataFrame:
    try:
        frame = pd.read_csv(path, usecols=lambda c: c in {*_COLUMNS, "source"})
    except ValueError as exc:
        msg = f"{path.name} is not a table of industrial sites: {exc}"
        raise ChartRenderError(msg) from exc
    missing = [c for c in _COLUMNS if c not in frame.columns]
    if missing:
        msg = f"{path.name} lacks the columns {', '.join(missing)}"
        raise ChartRenderError(msg)
    frame = frame.dropna(subset=["lat", "lon", "co2_t"])
    frame = frame[frame["co2_t"] > 0].copy()
    frame["sector"] = frame["sector"].where(frame["sector"].isin(SECTOR_STYLES), _OTHER)
    return frame


def _inside(frame: pd.DataFrame, window: Window) -> pd.Series:
    return (
        (frame["lon"] >= window.west)
        & (frame["lon"] <= window.east)
        & (frame["lat"] >= window.south)
        & (frame["lat"] <= window.north)
    )


def _points(part: pd.DataFrame, zoom: int) -> list[SitePoint]:
    points: list[SitePoint] = []
    # the largest first, so small sites draw on top
    for row in part.sort_values("co2_t", ascending=False).itertuples(index=False):
        tonnes = float(row.co2_t)
        source = _SOURCES.get(str(getattr(row, "source", "")), "")
        when = f"{int(row.year)}, {source}" if source else f"{int(row.year)}"
        sector = SECTOR_STYLES[str(row.sector)].nice_name
        tip = f"{row.name}: {sector}, {co2_label(tonnes)} CO2 ({when})"
        points.append(
            SitePoint(
                round(float(row.lon), 4),
                round(float(row.lat), 4),
                diameter(tonnes, zoom),
                tip,
            )
        )
    return points


def _left_out(path: Path | None, countries: Collection[str]) -> dict[str, float]:
    if path is None or not path.is_file():
        return {}
    table = pd.read_csv(path)
    table = table[table["country"].isin(countries)]
    return {
        str(reason): float(t)
        for reason, t in table.groupby("reason")["co2_t"].sum().items()
    }


def survey(
    path: Path,
    window: Window,
    zoom: int,
    countries: Collection[str] | None = None,
    left_out: Path | None = None,
) -> IndustrySurvey:
    """The sector groups to draw inside `window`, of `countries` when given
    (else every site in the window), each group's CO2 counted in full but its
    points cut at the zoom's floor."""
    frame = _read(path)
    if countries is not None:
        frame = frame[frame["country"].isin(countries)]
    frame = frame[_inside(frame, window)]
    if frame.empty:
        msg = "no industrial site of the table lies inside the window"
        raise ChartRenderError(msg)
    floor = min_kt(zoom) * 1e3
    totals = frame.groupby("sector")["co2_t"].sum().sort_values()
    groups = [
        SectorGroup(
            str(sector),
            _points(
                frame[(frame["sector"] == sector) & (frame["co2_t"] >= floor)], zoom
            ),
            float(totals[sector]),
            int((frame["sector"] == sector).sum()),
        )
        # the smallest sector first: the largest draws on top
        for sector in totals.index
    ]
    groups = [g for g in groups if g.points]
    if not groups:
        msg = (
            f"no industrial site of {min_kt(zoom):g} kt or more lies inside the window"
        )
        raise ChartRenderError(msg)
    years = (
        {
            _SOURCES.get(str(s), str(s)): int(y)
            for s, y in frame.groupby("source")["year"].max().items()
        }
        if "source" in frame.columns
        else {}
    )
    present = set(frame["country"])
    return IndustrySurvey(
        groups,
        float(frame["co2_t"].sum()),
        len(frame),
        years,
        # the build counts per country: a bbox holds parts of them
        _left_out(left_out, present) if countries is not None else {},
        present,
        _size_key(frame.loc[frame["co2_t"] >= floor, "co2_t"], zoom, floor),
    )
