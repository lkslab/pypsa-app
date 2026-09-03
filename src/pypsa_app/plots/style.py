"""House plot style: rcParams, the semantic carrier palette, the bullet
comparison mark, the map ground.

Ported from zygon's plots/zygon_style.py verbatim in computation and look,
fully typed. The FAM table carries pypsa-earth nice-name carriers and a
keyword fallback so unknown carriers land in the right semantic family.

Cards get all of this through lib.py; import this module directly only for
the knobs (THEME, color_for) or the map marks.

Basemap ground (draw_basemap) reads its cached land/border json from a
directory set through set_basemap_dir, replacing zygon's
Path(__file__)-relative cache -- the caller passes --basemaps DIR.
"""

from __future__ import annotations

import json
import math
import sys
import textwrap
from typing import TYPE_CHECKING, Any, cast

import matplotlib as mpl
import numpy as np
from matplotlib import patheffects
from matplotlib.collections import LineCollection
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.lines import Line2D
from matplotlib.patches import FancyArrowPatch, Patch, Rectangle
from matplotlib.patches import Polygon as MPoly
from matplotlib.transforms import Affine2D, offset_copy

from pypsa_app.plots import pack_rect

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from matplotlib.axes import Axes
    from matplotlib.colors import Colormap, Normalize
    from matplotlib.figure import Figure

# ── theme knobs (override, then call apply() again) ─────────────────────────
THEME: dict[str, Any] = {
    "bg": "#ffffff",
    "ink": "#26292b",
    "soft": "#5d6266",
    "faint": "#9aa0a4",
    "grid": "#e9ebed",
    "zero": "#3a3e41",
    "baseline": "#54595d",  # baseline marker color (bullet tick)
    "delta": "#a3542f",  # color for signed delta labels
    "ref": "#c1272d",  # validation reference overlay (dashed line +
    # source text) -- a clear red, unmissable over any carrier fill
    "land": "#eef0f1",
    "coast": "#b4babe",
    "ocean": "#ffffff",
    "graticule": "#eceeef",
    "border": "#8f959a",
    "border_soft": "#ccd1d4",  # admin-0 vs admin-1
    "font": "Barlow",  # falls back through font.sans-serif list
    "title_size": 20,
    "title_weight": 600,
    "tick_size": 11,
    "label_size": 12,
}

# semantic family base colors (wind=blues, solar=golds, hydro=teals, ...)
BASES: dict[str, str] = {
    "wind": "#33639c",
    "solar": "#c39a25",
    "hydro": "#2b7f72",
    "nuclear": "#bf6b2c",
    "gas": "#a05427",
    "oil": "#8f948d",
    "coal": "#40453f",
    "elec": "#2b3a67",
    "grid": "#748a5e",
    "heat": "#a84c44",
    "hp": "#55823f",
    "ev": "#8a9c33",
    "syn": "#39837a",
    "h2": "#8d5384",
    "co2": "#b25a63",
    "bio": "#8c7d3a",
    "other": "#8f948d",
}

# carrier -> (family, tint step). Extend freely; unknown carriers fall back
# to the keyword table below, then to ("other", 0).
FAM: dict[str, tuple[str, int]] = {
    "onwind": ("wind", 0),
    "offwind-ac": ("wind", 1),
    "offwind-dc": ("wind", 2),
    "offwind-float": ("wind", 3),
    "solar": ("solar", 0),
    "solar-hsat": ("solar", 1),
    "solar rooftop": ("solar", 2),
    "hydro": ("hydro", 0),
    "ror": ("hydro", 1),
    "PHS": ("hydro", 2),
    "nuclear": ("nuclear", 0),
    "gas": ("gas", 0),
    "OCGT": ("gas", 2),
    "CCGT": ("gas", 1),
    "urban central gas CHP": ("gas", 2),
    "urban central gas CHP CC": ("gas", 3),
    "urban central gas boiler": ("gas", 4),
    "urban decentral gas boiler": ("gas", 5),
    "rural gas boiler": ("gas", 6),
    "gas for industry": ("gas", 7),
    "oil": ("oil", 0),
    "oil primary": ("oil", 0),
    "oil refining": ("oil", 1),
    "agriculture machinery oil": ("oil", 2),
    "coal": ("coal", 0),
    "coal for industry": ("coal", 0),
    "lignite": ("coal", 1),
    "electricity": ("elec", 0),
    "industry electricity": ("elec", 1),
    "agriculture electricity": ("elec", 2),
    "agriculture machinery electric": ("elec", 3),
    "electricity distribution grid": ("grid", 0),
    "AC": ("grid", 1),
    "DC": ("grid", 2),
    "heat>500 industry": ("heat", 0),
    "urban central heat": ("heat", 1),
    "heat200-500 industry": ("heat", 1),
    "urban decentral heat": ("heat", 2),
    "heat100-200 industry": ("heat", 2),
    "rural heat": ("heat", 3),
    "low-temperature heat for industry": ("heat", 4),
    "agriculture heat": ("heat", 5),
    "urban central air heat pump": ("hp", 0),
    "urban decentral air heat pump": ("hp", 1),
    "rural ground heat pump": ("hp", 2),
    "rural air heat pump": ("hp", 2),
    "land transport EV": ("ev", 0),
    "battery": ("ev", 1),
    "home battery": ("ev", 2),
    "shipping methanol": ("syn", 0),
    "methanol": ("syn", 1),
    "industry methanol": ("syn", 1),
    "kerosene for aviation": ("syn", 2),
    "naphtha for industry": ("syn", 3),
    "methanolisation": ("syn", 4),
    "Fischer-Tropsch": ("syn", 1),
    "H2 Electrolysis": ("h2", 0),
    "H2": ("h2", 1),
    "SMR CC": ("h2", 2),
    "H2 Fuel Cell": ("h2", 3),
    "H2 pipeline": ("h2", 4),
    "DAC": ("co2", 0),
    "co2": ("co2", 1),
    "co2 sequestered": ("co2", 2),
    "process emissions CC": ("co2", 3),
    "process emissions": ("other", 1),
    "biomass": ("bio", 0),
    "solid biomass": ("bio", 0),
    "solid biomass for industry": ("bio", 0),
    "biogas": ("bio", 1),
    "NH3": ("other", 2),
    "other": ("other", 0),
    # pypsa-earth nice names + further carriers seen in the settled baselines
    "Onshore Wind": ("wind", 0),
    "Offshore Wind (AC)": ("wind", 1),
    "Offshore Wind (DC)": ("wind", 2),
    "Offshore Wind (Floating)": ("wind", 3),
    "Solar": ("solar", 0),
    "Csp": ("solar", 1),
    "csp": ("solar", 1),
    "Reservoir & Dam": ("hydro", 0),
    "Run of River": ("hydro", 1),
    "Pumped Hydro Storage": ("hydro", 2),
    "Nuclear": ("nuclear", 0),
    "Geothermal": ("heat", 1),
    "geothermal": ("heat", 1),
    "Combined-Cycle Gas": ("gas", 1),
    "Open-Cycle Gas": ("gas", 2),
    "Coal": ("coal", 0),
    "Oil": ("oil", 0),
    "Battery Storage": ("ev", 1),
    "EV battery": ("ev", 0),
    "BEV charger": ("ev", 2),
    "V2G": ("ev", 3),
    "H2 Store": ("h2", 1),
    "H2 turbine": ("h2", 3),
    "SMR": ("h2", 2),
    "Sabatier": ("syn", 4),
    "OCGT methanol": ("syn", 1),
    "Haber-Bosch": ("other", 2),
    "ammonia cracker": ("other", 2),
    "ammonia store": ("other", 2),
    "load": ("other", 0),
    "load shedding": ("co2", 0),
    # energy_flows synthetic nodes
    "ambient heat": ("hp", 3),
    "losses": ("other", 3),
    "other supply": ("other", 1),
    "other demand": ("other", 1),
    "transmission": ("grid", 1),
}
_TINT = [0, 0.22, 0.42, 0.58, 0.70, 0.78, 0.84, 0.89]  # per-family whitening

# ── front-end display names ─────────────────────────────────────────────────
# Raw pypsa carrier names never surface in a figure: every label/legend/tick
# goes through label_for(). Seeded from pypsa-eur's plotting nice_names
# (config/plotting.default.yaml:nice_names) and extended for the sector
# carriers; meta.json numbers ALWAYS keep the raw names -- the mapping is
# display-only, so pins never move. Extend NICE like FAM; carriers without
# an entry fall through the substring rules, then pass unchanged.
NICE: dict[str, str] = {
    "onwind": "Onshore Wind",
    "offwind-ac": "Offshore Wind (AC)",
    "offwind-dc": "Offshore Wind (DC)",
    "offwind-float": "Offshore Wind (Floating)",
    "solar": "Solar",
    "solar-hsat": "Solar (Tracking)",
    "solar rooftop": "Rooftop Solar",
    "ror": "Run of River",
    "hydro": "Reservoir Hydro",
    "PHS": "Pumped Hydro Storage",
    "battery": "Battery Storage",
    "home battery": "Home Battery",
    "OCGT": "Open-Cycle Gas",
    "CCGT": "Combined-Cycle Gas",
    "nuclear": "Nuclear",
    "coal": "Coal",
    "lignite": "Lignite",
    "oil": "Oil",
    "oil primary": "Oil (Primary)",
    "oil refining": "Oil Refining",
    "gas": "Gas",
    "biogas": "Biogas",
    "solid biomass": "Solid Biomass",
    "geothermal": "Geothermal",
    "csp": "Concentrating Solar",
    "H2": "Hydrogen",
    "H2 Electrolysis": "Electrolysis",
    "H2 electrolysis": "Electrolysis",
    "H2 Fuel Cell": "Hydrogen Fuel Cell",
    "H2 fuel cell": "Hydrogen Fuel Cell",
    "H2 turbine": "Hydrogen Turbine",
    "H2 pipeline": "Hydrogen Pipeline",
    "H2 pipeline retrofitted": "Hydrogen Pipeline (Retrofitted)",
    "H2 Store": "Hydrogen Storage",
    "SMR": "Steam Methane Reforming",
    "SMR CC": "SMR + Carbon Capture",
    "Sabatier": "Methanation (Sabatier)",
    "methanolisation": "Methanol Synthesis",
    "DAC": "Direct Air Capture",
    "co2": "CO2",
    "co2 stored": "CO2 Stored",
    "co2 sequestered": "CO2 Sequestered",
    "CO2 pipeline": "CO2 Pipeline",
    "V2G": "Vehicle-to-Grid",
    "BEV charger": "EV Charging",
    "EV battery": "EV Battery",
    "land transport EV": "EV Land Transport",
    "electricity distribution grid": "Distribution Grid",
    "low voltage": "Low Voltage",
    "electricity": "Electricity",
    "gas pipeline": "Gas Pipeline",
    "gas pipeline new": "Gas Pipeline (New)",
    "battery charger": "Battery Charging",
    "battery discharger": "Battery Discharging",
    "NH3": "Ammonia",
    "Haber-Bosch": "Ammonia Synthesis (Haber-Bosch)",
    "ammonia cracker": "Ammonia Cracker",
}
# sector prefixes: the model's heat-network vocabulary -> the front-end's
_NICE_SUB: list[tuple[str, str]] = [
    ("urban central", "district"),
    ("urban decentral", "urban"),
]


def label_for(carrier: str) -> str:
    """Front-end display name for a raw pypsa carrier: figure text only,
    never a data key."""
    c = str(carrier)
    if c in NICE:
        return NICE[c]
    for old, new in _NICE_SUB:
        if old in c:
            c = c.replace(old, new)
    return c


# substring fallback for carriers not named in FAM, checked in order --
# specific compounds before their generic stems
_KEYWORDS: list[tuple[str, tuple[str, int]]] = [
    ("heat pump", ("hp", 1)),
    ("water tank", ("heat", 4)),
    ("water pit", ("heat", 4)),
    ("solar thermal", ("heat", 5)),
    ("resistive", ("heat", 3)),
    ("vent", ("heat", 6)),
    ("biofuel", ("bio", 2)),
    ("biogas", ("bio", 1)),
    ("biomass", ("bio", 0)),
    ("wind", ("wind", 1)),
    ("csp", ("solar", 1)),
    ("solar", ("solar", 1)),
    ("hydro", ("hydro", 0)),
    ("battery", ("ev", 1)),
    ("hydrogen", ("h2", 1)),
    ("h2", ("h2", 1)),
    ("fischer", ("syn", 1)),
    ("methanol", ("syn", 1)),
    ("kerosene", ("syn", 2)),
    ("naphtha", ("syn", 3)),
    ("geothermal", ("heat", 1)),
    ("nuclear", ("nuclear", 0)),
    ("lignite", ("coal", 1)),
    ("coal", ("coal", 0)),
    ("gas", ("gas", 2)),
    ("oil", ("oil", 1)),
    ("dac", ("co2", 0)),
    ("sequester", ("co2", 2)),
    ("co2", ("co2", 1)),
    ("boiler", ("heat", 3)),
    ("heat", ("heat", 2)),
    ("electric", ("elec", 1)),
    ("grid", ("grid", 0)),
]


def shade(hexcol: str, t: float) -> str:
    """Mix toward white (t>0) or black (t<0)."""
    n = int(hexcol[1:], 16)
    r, g, b = n >> 16, (n >> 8) & 255, n & 255
    to = 255 if t >= 0 else 0
    k = abs(t)

    def mix(v: float) -> int:
        return round(v + (to - v) * k)

    return f"#{mix(r):02x}{mix(g):02x}{mix(b):02x}"


def color_for(carrier: str) -> str:
    fam_step = FAM.get(carrier)
    if fam_step is None:
        low = str(carrier).lower()
        fam_step = next((fs for key, fs in _KEYWORDS if key in low), ("other", 0))
    fam, step = fam_step
    return shade(BASES.get(fam, BASES["other"]), _TINT[min(step, len(_TINT) - 1)])


def horizon_shades(k: int) -> list[str]:
    """k shades of the electricity navy, light (early horizon) to full
    (latest) -- the pathway card's per-horizon coding."""
    if k <= 1:
        return [BASES["elec"]]
    return [shade(BASES["elec"], 0.55 * (k - 1 - j) / (k - 1)) for j in range(k)]


def apply() -> None:
    """Set global rcParams to the house style."""
    t = THEME
    mpl.rcParams.update(
        {
            "figure.facecolor": t["bg"],
            "axes.facecolor": t["bg"],
            "savefig.facecolor": t["bg"],
            "savefig.dpi": 200,
            "font.family": "sans-serif",
            "font.sans-serif": [t["font"], "Barlow", "Source Sans 3", "DejaVu Sans"],
            "text.color": t["ink"],
            "axes.edgecolor": t["zero"],
            "axes.labelcolor": t["soft"],
            "axes.labelsize": t["label_size"],
            "axes.titlesize": t["title_size"],
            "axes.titleweight": str(t["title_weight"]),
            "axes.titlelocation": "left",
            "axes.titlepad": 14,
            "axes.grid": True,
            "grid.color": t["grid"],
            "grid.linewidth": 1.0,
            "axes.axisbelow": True,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "axes.spines.left": False,  # zero/bottom axis drawn strong, rest open
            "xtick.color": t["soft"],
            "ytick.color": t["soft"],
            "xtick.labelsize": t["tick_size"],
            "ytick.labelsize": t["tick_size"],
            "xtick.direction": "out",
            "ytick.direction": "out",
            "legend.frameon": False,
            "legend.fontsize": t["tick_size"],
            "lines.linewidth": 1.5,
        }
    )


# ── house comparison mark: filled run bar + baseline tick ("bullet") ─────────
def bullet_barh(
    ax: Axes,
    labels: Sequence[str],
    run: Sequence[float],
    base: Sequence[float],
    colors: Sequence[str],
    unit: str = "",
    delta_min_frac: float = 0.0075,
) -> None:
    """Horizontal bars for run values with a baseline tick marker per row,
    value + signed-delta labels at bar tips. labels top-to-bottom."""
    t = THEME
    n = len(labels)
    ys = np.arange(n)[::-1]
    run_a, base_a = np.asarray(run, float), np.asarray(base, float)
    ax.barh(ys, run_a, height=0.52, color=colors, zorder=3)
    ax.scatter(
        base_a, ys, marker="|", s=260, color=t["baseline"], linewidth=2.2, zorder=4
    )
    ax.set_yticks(ys, labels)
    ax.axvline(0, color=t["zero"], lw=1.4, zorder=5)
    span = max(
        abs(np.min([run_a.min(), base_a.min(), 0])), np.max([run_a.max(), base_a.max()])
    )
    for y, r, b in zip(ys, run_a, base_a, strict=False):
        d = r - b
        tip = min(r, b) if r < 0 else max(r, b)
        ha, off = ("right", -span * 0.012) if r < 0 else ("left", span * 0.012)
        s = f"{r:,.1f}"
        if abs(d) > span * delta_min_frac:
            s += f"  {'+' if d >= 0 else '−'}{abs(d):,.1f}"  # noqa: RUF001 (vendored design handoff: a typographic minus, not a hyphen)
            head, tail = s.split("  ")
            ax.annotate(
                tail,
                (tip + off, y),
                ha=ha,
                va="center",
                color=t["delta"],
                fontsize=9.5,
                xytext=(
                    len(head) * 6 * (1 if r >= 0 else -1) + 8 * (1 if r >= 0 else -1),
                    0,
                ),
                textcoords="offset points",
            )
        ax.annotate(
            s.split("  ")[0],
            (tip + off, y),
            ha=ha,
            va="center",
            color=t["ink"],
            fontsize=9.5,
            fontweight=600,
        )
    if unit:
        ax.set_xlabel(unit)
    ax.margins(x=0.14)


# ── house comparison mark #2: one stacked bar per network ───────────────────
_READABLE_LUM_THRESHOLD = 140  # 0-255 luminance split between light and dark fills


def _text_on(hexcol: str) -> str:
    """Readable label color on a filled segment (white on dark fills)."""
    n = int(hexcol[1:], 16)
    lum = 0.299 * (n >> 16) + 0.587 * ((n >> 8) & 255) + 0.114 * (n & 255)
    return str(THEME["bg"] if lum < _READABLE_LUM_THRESHOLD else THEME["ink"])


def stacked_bars(  # noqa: PLR0913, PLR0917 (matches the interface's fixed stacked_bars signature, ported from zygon)
    ax: Axes,
    labels: Sequence[str],
    series: Mapping[str, Mapping[str, float]],
    order: Sequence[str],
    colors: Mapping[str, str],
    unit: str = "",
    totals: Sequence[float] | None = None,
    marks: Sequence[float | None] | None = None,
    mark_label: str = "",
    fmt: str = "{:,.1f}",
    label_width_in: float | None = None,
    seg_min_frac: float = 0.04,
    delta_min_frac: float = 0.0075,
) -> None:
    """One stacked bar per network, side by side (labels left to right);
    segments are carriers drawn in `order`, filled from the semantic palette.

    series  {label: {carrier: value}}; missing carriers read 0.
    totals  headline number annotated over each bar (default: the stack sum);
            the signed delta vs the FIRST label is labelled from these.
    marks   per-bar reference level (a CO2 cap, a target) drawn in the
            baseline color across the bar -- the bullet tick's sibling; None
            entries are skipped.

    Positive segments stack up from zero, negative segments down, so an
    energy balance reads + supply / - withdrawal on one axis."""
    t = THEME
    xs = np.arange(len(labels), dtype=float)
    if totals is None:
        totals = [sum(series[lab].get(c, 0.0) for c in order) for lab in labels]
    # the tallest half-stack sets every threshold (a balance sums to ~0, so
    # the stack extent -- not the total -- is what the reader sees)
    extent = max(
        [
            abs(sum(v for v in (series[lab].get(c, 0.0) for c in order) if v > 0))
            for lab in labels
        ]
        + [
            abs(sum(v for v in (series[lab].get(c, 0.0) for c in order) if v < 0))
            for lab in labels
        ]
        + [1e-9]
    )
    up, down = np.zeros(len(labels)), np.zeros(len(labels))
    for c in order:
        vals = np.array([series[lab].get(c, 0.0) for lab in labels], float)
        bottoms = np.where(vals >= 0, up, down)
        ax.bar(
            xs,
            vals,
            bottom=bottoms,
            width=0.62,
            color=colors.get(c),
            label=label_for(c),
            zorder=3,
            edgecolor=t["bg"],
            linewidth=0.6,
        )
        for x, v, b in zip(xs, vals, bottoms, strict=False):
            if abs(v) >= seg_min_frac * extent:
                ax.annotate(
                    fmt.format(v),
                    (x, b + v / 2),
                    ha="center",
                    va="center",
                    fontsize=8.5,
                    zorder=4,
                    color=_text_on(colors.get(c, BASES["other"])),
                )
        up = np.where(vals >= 0, up + vals, up)
        down = np.where(vals < 0, down + vals, down)

    named = False
    for i, m in enumerate(marks or []):
        if m is None:
            continue
        label_kw = {} if named or not mark_label else {"label": mark_label}
        ax.hlines(
            m,
            xs[i] - 0.34,
            xs[i] + 0.34,
            color=t["baseline"],
            lw=2.2,
            zorder=6,
            **label_kw,
        )
        named = True

    for x, tot, top in zip(xs, totals, up, strict=False):
        d = tot - totals[0]
        show_d = x > 0 and abs(d) > extent * delta_min_frac
        y, off = top + extent * 0.02, (-3 if show_d else 0)
        ax.annotate(
            fmt.format(tot),
            (x, y),
            ha="right" if show_d else "center",
            va="bottom",
            color=t["ink"],
            fontsize=10,
            fontweight=600,
            xytext=(off, 0),
            textcoords="offset points",
            zorder=4,
        )
        if show_d:
            ax.annotate(
                f"{'+' if d >= 0 else '−'}{abs(d):,.1f}",  # noqa: RUF001 (vendored design handoff: a typographic minus, not a hyphen)
                (x, y),
                ha="left",
                va="bottom",
                color=t["delta"],
                fontsize=9.5,
                xytext=(3, 0),
                textcoords="offset points",
                zorder=4,
            )

    # network names are free text -- wrap them to the room each bar has
    fig = cast("Figure", ax.figure)
    avail = label_width_in or (
        fig.get_size_inches()[0] * ax.get_position().width / len(labels)
    )
    ax.set_xticks(
        xs, [textwrap.fill(str(lab), max(8, int(avail / 0.075))) for lab in labels]
    )
    ax.axhline(0, color=t["zero"], lw=1.4, zorder=5)
    ax.xaxis.grid(visible=False)
    ax.tick_params(axis="x", length=0)
    ax.spines["bottom"].set_visible(False)  # the zero line IS the axis
    ax.set_xlim(-0.7, len(labels) - 0.3)
    ax.margins(y=0.14)
    if unit:
        ax.set_ylabel(unit)
    handles, names = ax.get_legend_handles_labels()
    ax.legend(
        handles[::-1],
        names[::-1],
        loc="upper left",
        bbox_to_anchor=(1.01, 1.0),
        fontsize=9.5,
        handlelength=1.1,
    )


# ── validation reference overlay: dashed line + inline source text ──────────
def ref_lines(
    ax: Axes,
    items: Sequence[Mapping[str, Any]],
    orient: str = "h",
    fmt: str = "{:,.1f}",
) -> None:
    """External validation data points drawn over the bars: for each item a
    dashed line at its value plus its source text ("IEA 2023: 28.0"). NOT a
    comparison mark (never a legend entry) -- the inline source text IS the
    identification.

    items   [{"value": float, "label": str, "pos": row/bar index | None}];
            pos=None draws an axis-wide line (totals).
    orient  "h" = horizontal-bar axes (vertical lines at x=value),
            "v" = stacked-bar axes (horizontal lines at y=value).

    Lines go through vlines/hlines (data-coord collections), never
    axvline/axhline: a reference beyond the bar span must widen autoscale."""
    t = THEME
    halo = [patheffects.withStroke(linewidth=2.5, foreground=t["bg"])]
    dash = {"color": t["ref"], "lw": 1.8, "ls": (0, (4, 2)), "zorder": 6}
    text = {
        "fontsize": 8,
        "color": t["ref"],
        "zorder": 7,
        "path_effects": halo,
        "textcoords": "offset points",
    }
    groups: dict[Any, list[Mapping[str, Any]]] = {}
    for it in items:
        groups.setdefault(it.get("pos"), []).append(it)
    for pos, group in groups.items():
        # deterministic collision rule: within one row/bar (or the axis-wide
        # group), sort by value and alternate the text side
        for k, it in enumerate(sorted(group, key=lambda i: i["value"])):
            v, above = it["value"], k % 2 == 0
            txt = f"{it['label']}: {fmt.format(v)}"
            if orient == "h":
                if pos is None:
                    y0, y1 = ax.dataLim.y0, ax.dataLim.y1
                    ax.vlines(v, y0, y1, **dash)
                    # blended transform: text pinned inside the axes top or
                    # bottom regardless of final autoscale
                    ax.annotate(
                        txt,
                        (v, 0.99 if above else 0.01),
                        xycoords=ax.get_xaxis_transform(),
                        ha="center",
                        va="top" if above else "bottom",
                        xytext=(0, 0),
                        **text,
                    )
                else:
                    ax.vlines(v, pos - 0.38, pos + 0.38, **dash)
                    ax.annotate(
                        txt,
                        (v, pos + 0.38 if above else pos - 0.38),
                        ha="center",
                        va="bottom" if above else "top",
                        xytext=(0, 2 if above else -2),
                        **text,
                    )
            else:
                if pos is None:
                    x0, x1 = ax.get_xlim()
                    ax.hlines(v, x0 + 0.04 * (x1 - x0), x1 - 0.04 * (x1 - x0), **dash)
                    tx, ha = x0 + 0.04 * (x1 - x0), "left"
                else:
                    ax.hlines(v, pos - 0.34, pos + 0.34, **dash)
                    tx, ha = pos, "center"
                ax.annotate(
                    txt,
                    (tx, v),
                    ha=ha,
                    va="bottom" if above else "top",
                    xytext=(0, 2 if above else -2),
                    **text,
                )


_INSET_MIN_FRACTION = 0.01  # below this, the already-built inset is invisibly small


# ── map marks: carrier-split packed node blocks + their size legend ─────────
def node_blocks(  # noqa: PLR0913, PLR0917 (matches the interface's fixed node_blocks signature, ported from zygon)
    ax: Axes,
    x: float,
    y: float,
    parts: Sequence[tuple[str, float]],
    area: float,
    aspect: float = 1.0,
    zorder: float = 3,
    insets: Sequence[float] | None = None,
) -> tuple[float, float]:
    """Carrier-split packed rectangles at a map node: parts = [(color, value),
    ...] SORTED descending by value; the pieces pack flush around the node
    (pack_rect: no gaps, no holes, aspect within [1:2, 2:1], big pieces
    innermost), each rectangle's area proportional to its value, total
    footprint = `area` in data-x^2 units. aspect (the axes' y/x aspect)
    squashes y so squares render square on a lat/lon axes. insets (optional,
    parallel to parts) are area fractions [0, 1]: each draws a low-alpha
    grey rectangle flush in its part's lower-left corner covering that
    fraction of the part's area -- the already-built share, the colored
    remainder reading as expansion. Returns the footprint's y-extents
    (above, below) in squashed data units, for label placement."""
    tr = Affine2D().scale(1.0, 1.0 / aspect).translate(x, y) + ax.transData
    total = sum(v for _, v in parts)
    if total <= 0 or area <= 0:
        return 0.0, 0.0
    if insets is None:
        insets = [0.0] * len(parts)
    keep = [(c, v, f) for (c, v), f in zip(parts, insets, strict=False) if v > 0]
    placed = pack_rect.pack_safe([area * v / total for _, v, _f in keep])
    for (color, _, frac), (cx, cy, hw, hh) in zip(keep, placed, strict=False):
        ax.add_patch(
            Rectangle(
                (cx - hw, cy - hh),
                2 * hw,
                2 * hh,
                facecolor=color,
                edgecolor=THEME["ink"],
                linewidth=0.7,
                transform=tr,
                zorder=zorder,
            )
        )
        clipped = min(max(frac, 0.0), 1.0)
        if clipped > _INSET_MIN_FRACTION:
            # sqrt on both half-extents: a scaled-down copy of the parent
            # whose area is exactly f x the parent's
            s = math.sqrt(clipped)
            ax.add_patch(
                Rectangle(
                    (cx - hw, cy - hh),
                    2 * hw * s,
                    2 * hh * s,
                    facecolor=THEME["baseline"],
                    alpha=0.35,
                    edgecolor="none",
                    transform=tr,
                    zorder=zorder + 0.1,
                )
            )
    return (
        max(b[1] + b[3] for b in placed) / aspect,
        -min(b[1] - b[3] for b in placed) / aspect,
    )


def map_size_legend(
    ax: Axes,
    extent: tuple[float, float, float, float],
    values: Sequence[float],
    areas: Sequence[float],
    aspect: float = 1.0,
    fmt: str = "{:,.0f} GW",
) -> None:
    """Reference squares for a node_blocks map (side = sqrt of the footprint
    a node of that GW would get), bottom-left-aligned nested in the
    lower-left map corner, each labelled at its top-right corner."""
    t = THEME
    x0, x1, y0, y1 = extent
    cx = x0 + 0.04 * (x1 - x0)
    base = y0 + 0.045 * (y1 - y0)
    tr = Affine2D().scale(1.0, 1.0 / aspect).translate(cx, base) + ax.transData
    for v, a in sorted(zip(values, areas, strict=False), key=lambda p: -p[1]):
        s = math.sqrt(a)
        ax.add_patch(
            Rectangle(
                (0, 0),
                s,
                s,
                facecolor="none",
                edgecolor=t["soft"],
                linewidth=1.0,
                transform=tr,
                zorder=3,
            )
        )
        ax.annotate(
            fmt.format(v),
            (cx + s, base + s / aspect),
            ha="left",
            va="center",
            fontsize=8,
            color=t["soft"],
            zorder=3,
            xytext=(2, 0),
            textcoords="offset points",
        )


def _flow_arrowstyle(
    val: float, wmax: float, max_tail_pt: float = 6.5
) -> tuple[str, float]:
    """Arrowstyle string for a gross-flow arrow: tail width proportional to
    val/wmax in points, head kept visible even for hairline tails. Returns
    (style, tail_pt)."""
    tail = 0.8 + (max_tail_pt - 0.8) * val / wmax
    head_w = max(2.6, 2.1 * tail)
    head_l = max(3.4, 1.5 * head_w)
    return (
        f"simple,head_length={head_l:.2f},head_width={head_w:.2f},tail_width={tail:.2f}"
    ), tail


_MIN_CORRIDOR_LENGTH = 1e-9  # display-space points; below this p0 == p1


def flow_arrows(  # noqa: PLR0913, PLR0917 (matches the interface's fixed flow_arrows signature, ported from zygon)
    ax: Axes,
    p0: tuple[float, float],
    p1: tuple[float, float],
    fwd: float,
    bwd: float,
    wmax: float,
    color: str,
    min_frac: float = 0.005,
    gap_pt: float = 1.6,
    zorder: float = 2,
) -> None:
    """Two-way gross-flow mark for a map corridor: one arrow per direction,
    each offset to the right of its own travel direction (the two-way-
    traffic reading), tail width proportional to value/wmax. The offset is
    computed in display space, so the lat/lon aspect correction needs no
    manual math. A direction below min_frac*wmax draws no arrow -- an idle
    direction stays invisible, an idle corridor is just its base line."""
    if wmax <= 0:
        return
    disp0, disp1 = ax.transData.transform([p0, p1])
    dx, dy = disp1[0] - disp0[0], disp1[1] - disp0[1]
    norm = math.hypot(dx, dy)
    if norm < _MIN_CORRIDOR_LENGTH:
        return
    ux, uy = dx / norm, dy / norm
    for val, (a, b), sign in ((fwd, (p0, p1), 1.0), (bwd, (p1, p0), -1.0)):
        if val < min_frac * wmax:
            continue
        style, tail = _flow_arrowstyle(val, wmax)
        off = gap_pt + tail / 2  # right of travel, in points
        tr = offset_copy(
            ax.transData,
            fig=cast("Figure", ax.figure),
            x=sign * uy * off,
            y=-sign * ux * off,
            units="points",
        )
        ax.add_patch(
            FancyArrowPatch(
                a,
                b,
                transform=tr,
                shrinkA=9,
                shrinkB=9,
                arrowstyle=style,
                mutation_scale=1.0,
                facecolor=color,
                edgecolor="none",
                zorder=zorder,
            )
        )


def map_flow_legend(
    ax: Axes,
    extent: tuple[float, float, float, float],
    values: Sequence[float],
    wmax: float,
    color: str,
    unit: str = "TWh",
    fmt: str = "{:,.3g}",
) -> None:
    """Reference arrows for a flow_arrows map, stacked in the lower-left
    corner (map_size_legend's sibling), each labelled with the per-direction
    gross flow it stands for."""
    t = THEME
    x0, x1, y0, y1 = extent
    cx = x0 + 0.04 * (x1 - x0)
    cy = y0 + 0.045 * (y1 - y0)
    for v in sorted(values):
        style, _ = _flow_arrowstyle(v, wmax)
        ax.add_patch(
            FancyArrowPatch(
                (cx, cy),
                (cx + 0.09 * (x1 - x0), cy),
                arrowstyle=style,
                mutation_scale=1.0,
                facecolor=color,
                edgecolor="none",
                zorder=3,
            )
        )
        ax.annotate(
            f"{fmt.format(v)} {unit}",
            (cx + 0.09 * (x1 - x0), cy),
            ha="left",
            va="center",
            fontsize=8,
            color=t["soft"],
            zorder=3,
            xytext=(4, 0),
            textcoords="offset points",
        )
        cy += 0.038 * (y1 - y0)


def region_cmap(base_hex: str) -> LinearSegmentedColormap:
    """Sequential choropleth ramp inside ONE semantic family: near-white
    tint of the base up to a slightly darkened base -- an electricity map
    reads navy, an H2 map plum, without leaving the house palette."""
    # start at a clearly-tinted light shade, not white: the palest cell must
    # still read as a cell against the neutral land fill
    return LinearSegmentedColormap.from_list(
        "zygon_region",
        [
            shade(base_hex, 0.84),
            shade(base_hex, 0.5),
            shade(base_hex, 0.0),
            shade(base_hex, -0.12),
        ],
    )


def region_fill(
    ax: Axes,
    rings_by_node: Mapping[str, Sequence[Sequence[tuple[float, float]]]],
    values: Mapping[str, float],
    cmap: Colormap,
    norm: Normalize,
    zorder: float = 0.9,
) -> None:
    """The choropleth mark: each node's onshore-region rings filled by its
    value through cmap/norm, thin bg-colored borders so neighbouring cells
    separate. Nodes missing from `values` are left unfilled (the card draws
    their dot regardless)."""
    for node, rings in rings_by_node.items():
        if node not in values:
            continue
        col = cmap(norm(values[node]))
        for ring in rings:
            ax.add_patch(
                MPoly(
                    [(x, y) for x, y in ring],
                    closed=True,
                    facecolor=col,
                    edgecolor=THEME["bg"],
                    linewidth=0.7,
                    zorder=zorder,
                )
            )


def draw_model_regions(
    ax: Axes, rings: Sequence[Sequence[tuple[float, float]]], zorder: float = 0.8
) -> None:
    """The regions the MODEL actually sees (per-bus onshore Voronoi cells)
    as thin dashed outlines over the geographic ground -- the reader can
    tell model resolution from geography at a glance. rings = list of
    lon/lat coordinate rings (see lib.onshore_regions)."""
    if not rings:
        return
    ax.add_collection(
        LineCollection(
            [[(x, y) for x, y in ring] for ring in rings],
            colors=THEME["faint"],
            linewidths=0.55,
            linestyles=(0, (3, 2)),
            zorder=zorder,
        )
    )


# ── basemap: real coastline ground for network maps ─────────────────────────
# Cache files (_land50m.json, _admin1_10m.json, _admin0_50m.json) come from
# --basemaps DIR, set through set_basemap_dir -- replaces zygon's
# Path(__file__)-relative repo cache. Missing directory or file degrades to
# no ground at all (one stderr note), rather than zygon's graticule-only
# fallback: the caller chose not to pass basemaps, so the figure says so.
_BASEMAP_FILES = ("_land50m.json", "_admin1_10m.json", "_admin0_50m.json")
_basemap_dir: Path | None = None
_warned_no_basemap = False
_borderline_cache: dict[str, list[list[tuple[float, float]]]] = {}


def set_basemap_dir(path: Path | None) -> None:
    """Directory holding the committed basemap json caches, or None to draw
    no ground at all."""
    global _basemap_dir, _warned_no_basemap  # noqa: PLW0603 (module-level cache reset, mirrors the dir it guards)
    _basemap_dir = path
    _warned_no_basemap = False
    _borderline_cache.clear()


def _load_land() -> list[list[list[tuple[float, float]]]]:
    if _basemap_dir is None:
        return []
    with (_basemap_dir / "_land50m.json").open() as f:
        topo = json.load(f)
    tr = topo["transform"]
    arcs: list[list[tuple[float, float]]] = []
    for arc in topo["arcs"]:
        pts: list[tuple[float, float]] = []
        x = y = 0.0
        for dx, dy in arc:
            x += dx
            y += dy
            pts.append(
                (
                    x * tr["scale"][0] + tr["translate"][0],
                    y * tr["scale"][1] + tr["translate"][1],
                )
            )
        arcs.append(pts)

    def ring(idx: list[int]) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        for i in idx:
            a = arcs[i] if i >= 0 else arcs[~i][::-1]
            out.extend(a if not out else a[1:])
        return out

    geom = topo["objects"]["land"]["geometries"][0]
    return [[ring(r) for r in poly] for poly in geom["arcs"]]


def _load_borderlines(fname: str) -> list[list[tuple[float, float]]]:
    """Boundary polylines from the committed basemap cache. Missing cache
    means no borders, no noise."""
    if fname in _borderline_cache:
        return _borderline_cache[fname]
    lines: list[list[tuple[float, float]]] = []
    if _basemap_dir is not None:
        try:
            with (_basemap_dir / fname).open() as f:
                lines = json.load(f)["lines"]
        except (OSError, ValueError, KeyError):
            lines = []
    _borderline_cache[fname] = lines
    return lines


def draw_basemap(
    ax: Axes, extent: tuple[float, float, float, float], graticule_step: int = 2
) -> None:
    """Plate-carree-ish ground: land polygons, admin boundaries (regional
    thin, country thick) plus graticule, clipped to extent. extent =
    (lon_min, lon_max, lat_min, lat_max). Call before plotting the network.
    Draws nothing and prints one stderr note when no basemap directory is
    set or a cache file is missing."""
    global _warned_no_basemap  # noqa: PLW0603 (one-time warn flag, see set_basemap_dir)
    missing = _basemap_dir is None or any(
        not (_basemap_dir / f).is_file() for f in _BASEMAP_FILES
    )
    if missing:
        if not _warned_no_basemap:
            _warned_no_basemap = True
            print(  # noqa: T201 (the card contract's stderr note for a missing basemap ground)
                "note: no basemap directory set, maps render without a "
                "coastline ground (--basemaps DIR)",
                file=sys.stderr,
            )
        return
    t = THEME
    x0, x1, y0, y1 = extent
    ax.set_facecolor(t["ocean"])
    for poly in _load_land():
        ext = poly[0]
        xs = [p[0] for p in ext]
        ys = [p[1] for p in ext]
        if max(xs) < x0 - 2 or min(xs) > x1 + 2 or max(ys) < y0 - 2 or min(ys) > y1 + 2:
            continue
        ax.add_patch(
            MPoly(
                ext,
                closed=True,
                facecolor=t["land"],
                edgecolor=t["coast"],
                linewidth=0.9,
                zorder=0,
            )
        )
    # admin boundaries: regional (admin-1) faint and thin under country
    # (admin-0) darker and thick -- both world-wide caches, bbox-clipped here
    for fname, color, lw, z in (
        ("_admin1_10m.json", t["border_soft"], 0.45, 0.6),
        ("_admin0_50m.json", t["border"], 1.0, 0.7),
    ):
        keep = []
        for line in _load_borderlines(fname):
            xs = [p[0] for p in line]
            ys = [p[1] for p in line]
            if max(xs) < x0 or min(xs) > x1 or max(ys) < y0 or min(ys) > y1:
                continue
            keep.append(line)
        if keep:
            ax.add_collection(
                LineCollection(
                    keep, colors=color, linewidths=lw, zorder=z, capstyle="round"
                )
            )
    for lon in range(math.ceil(x0), math.floor(x1) + 1, graticule_step):
        ax.axvline(lon, color=t["graticule"], lw=0.7, zorder=0.5)
    for lat in range(math.ceil(y0), math.floor(y1) + 1, graticule_step):
        ax.axhline(lat, color=t["graticule"], lw=0.7, zorder=0.5)
    ax.set_xlim(x0, x1)
    ax.set_ylim(y0, y1)
    # approximate aspect correction for mid-latitudes
    ax.set_aspect(1 / math.cos(math.radians((y0 + y1) / 2)))
    ax.set_xticks([])
    ax.set_yticks([])
    ax.grid(visible=False)
    for s in ax.spines.values():
        s.set_visible(True)
        s.set_color(t["faint"])
        s.set_linewidth(1)


# module-level re-export so `from pypsa_app.plots.style import Patch, Line2D`
# is unnecessary: barh_vs (lib.py) builds its legend handles from these
__all__ = [
    "BASES",
    "FAM",
    "NICE",
    "THEME",
    "Line2D",
    "Patch",
    "apply",
    "bullet_barh",
    "color_for",
    "draw_basemap",
    "draw_model_regions",
    "flow_arrows",
    "horizon_shades",
    "label_for",
    "map_flow_legend",
    "map_size_legend",
    "node_blocks",
    "ref_lines",
    "region_cmap",
    "region_fill",
    "set_basemap_dir",
    "shade",
    "stacked_bars",
]
