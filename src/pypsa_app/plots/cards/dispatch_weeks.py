#!/usr/bin/env python
"""dispatch_weeks: the hourly electricity balance over contrasting weeks.

The dispatch card renders the whole year, which is unreadable at figure
width. This card zooms to a small set of windows (default: two one-week
windows auto-picked from the plotted network's own load, the
heaviest-load week and the lightest-load week) and draws the full AC-bus
balance at model resolution in one panel per window: supply stacks up
(generators, storage discharge and power-delivering links at their
electricity port), withdrawals stack down (battery charging,
electrolysis), dashed line = electricity load. The stack closes exactly
on load in every hour. Reading links matters: a system that serves demand
through conversion links (CSP, battery dischargers, fuel cells) looks
almost empty in a generators-only stack.

Flexible across one or two networks: plotting a run adds the reference as
a second row on top (a network renders against --reference automatically),
plotting a single network, or --reference none, renders one row. Columns
are the windows, one shared GW scale everywhere.

Ported from zygon's plots/dispatch_weeks.py onto the --source/--reference
CLI contract (lib.py's module docstring).

    python -m pypsa_app.plots.cards.dispatch_weeks --network NC \
        --source '{"kind": "network"}' --outdir DIR
"""

from __future__ import annotations

import math
import sys
from typing import TYPE_CHECKING, Any

import pandas as pd

from pypsa_app.plots import lib
from pypsa_app.plots import style as house_style

if TYPE_CHECKING:
    import pypsa
    from matplotlib.axes import Axes

    Window = tuple[str, str]

PLOT_ID = "dispatch_weeks"
SCHEMA = {
    "windows": {
        "type": list,
        "default": [],
        "help": "override the auto-picked windows: 1-3 objects "
        '{"label": str, "start": "YYYY-MM-DD"}',
    },
    "days": {"type": int, "default": 7, "help": "window length in days"},
    "top": {
        "type": int,
        "default": 12,
        "help": "largest carriers stacked individually; the rest fold into "
        "'other' (meta numbers stay unfolded)",
    },
    "title": {"type": str, "default": "", "help": "figure title override"},
}

# a window needs enough snapshots to draw a stack: below this many hours per
# window, fall back to one full-span panel instead
_MIN_HOURS_PER_WINDOW = 12
_MAX_WINDOWS = 3
# a carrier's windowed |MW| below this rounds to nothing, dropped from the
# shared order entirely
_NEGLIGIBLE_MW = 1e-3
# a window's per-carrier energy below this GWh rounds to nothing in the numbers
_MIN_GWH = 0.005


def balance(n: pypsa.Network) -> tuple[pd.DataFrame, pd.Series]:
    """(supply+withdrawal MW by carrier, load MW) at the electricity buses.

    Every component that touches an AC bus is read at that bus: generators
    and storage_units by p, links by the NEGATED p<i> of each electricity
    port (so a discharger delivering power is positive and a charger
    drawing it is negative). Load-shedding pseudo-generators are dropped."""
    elec = lib.elec_buses(n)
    parts: dict[str, pd.Series] = {}

    def add(frame: pd.DataFrame) -> None:
        for c in frame.columns:
            parts[c] = parts.get(c, 0.0) + frame[c]

    components = (("generators", "generators_t"), ("storage_units", "storage_units_t"))
    for comp, tname in components:
        df = getattr(n, comp)
        if df.empty:
            continue
        df = df[df.bus.isin(elec) & ~df.carrier.isin(lib.PSEUDO_CARRIERS)]
        pt = getattr(n, tname).p
        cols = [c for c in df.index if c in pt.columns]
        if cols:
            add(pt[cols].T.groupby(df.carrier.reindex(cols)).sum().T)

    lk = n.links
    if not lk.empty:
        ports = sorted({c[3:] for c in lk.columns if c.startswith("bus")})
        for i in ports:
            pt = n.links_t.get(f"p{i}")
            if pt is None or pt.empty:
                continue
            sub = lk[lk[f"bus{i}"].isin(elec) & ~lk.carrier.isin(lib.PSEUDO_CARRIERS)]
            cols = [c for c in sub.index if c in pt.columns]
            if cols:
                add((-pt[cols]).T.groupby(sub.carrier.reindex(cols)).sum().T)

    if not parts:
        sys.exit(
            "error: network has no dispatch time series at its electricity "
            "buses -- is it solved?"
        )
    bal = pd.DataFrame(parts).fillna(0.0)
    ld = n.loads[n.loads.bus.isin(elec)]
    dyn = n.loads_t.p_set
    load = pd.DataFrame(
        {
            name: (
                dyn[name]
                if name in dyn.columns
                else pd.Series(n.loads.loc[name, "p_set"], index=n.snapshots)
            )
            for name in ld.index
        }
    ).sum(axis=1)
    return bal, load


def window(df: pd.DataFrame | pd.Series, start: str, days: int) -> Any:
    """The rows inside [start, start + days), by TIME, not position, so
    coarse (3h) snapshot grids window correctly."""
    t0 = pd.Timestamp(start)
    return df[(df.index >= t0) & (df.index < t0 + pd.Timedelta(days=days))]


def pick_windows(load: pd.Series, days: int) -> list[Window]:
    """[(label, start)] chosen from the plotted network's own load, the
    heaviest-load and the lightest-load window, candidate starts at day
    boundaries, deterministic so QA pins hold."""
    idx = load.index
    span = pd.Timedelta(days=days)
    step = idx[1] - idx[0] if len(idx) > 1 else pd.Timedelta(hours=1)
    starts = [d for d in sorted(set(idx.normalize())) if d + span <= idx[-1] + step]
    if not starts:
        return [("full span", str(idx[0].date()))]
    scored = {t0: float(window(load, str(t0), days).mean()) for t0 in starts}
    hi = max(starts, key=lambda t: scored[t])
    lo = min(starts, key=lambda t: scored[t])
    if hi == lo:
        return [("heaviest load", str(hi.date()))]
    return [("heaviest load", str(hi.date())), ("lightest load", str(lo.date()))]


def read_windows(p: lib.Params) -> list[Window]:
    """params['windows'] (or auto later): validated [(label, start)]."""
    out: list[Window] = []
    for i, w in enumerate(p["windows"]):
        if not isinstance(w, dict) or not w.get("label") or not w.get("start"):
            sys.exit(
                "error: param 'windows' entries must be objects "
                '{"label": str, "start": "YYYY-MM-DD"} -- entry '
                f"{i} is {w!r}"
            )
        try:
            pd.Timestamp(w["start"])
        except ValueError:
            sys.exit(
                f"error: windows[{i}].start {w['start']!r} is not a parseable date"
            )
        out.append((str(w["label"]), str(w["start"])))
    if len(out) > _MAX_WINDOWS:
        sys.exit(
            "error: param 'windows' takes at most 3 windows -- the panels "
            "stop being readable beyond that"
        )
    return out


def draw(
    ax: Axes,
    bal: pd.DataFrame,
    load: pd.Series,
    order: list[str],
    cols: dict[str, str],
    ylabel: str,
    title: str,
) -> None:
    x = range(len(bal))
    pos = [bal[c].clip(lower=0).to_numpy() / 1e3 for c in order]
    neg = [bal[c].clip(upper=0).to_numpy() / 1e3 for c in order]
    colors = [cols[c] for c in order]
    labels = [house_style.label_for(c) for c in order]
    ax.stackplot(x, pos, colors=colors, alpha=0.9, labels=labels)
    if any(v.min() < 0 for v in neg):
        ax.stackplot(x, neg, colors=colors, alpha=0.9)
    ax.plot(
        x,
        load.to_numpy() / 1e3,
        ls="--",
        color=house_style.THEME["ink"],
        lw=1.5,
        label="electricity load",
    )
    ax.axhline(0, color=house_style.THEME["zero"], lw=1.4, zorder=5)
    dates = bal.index.normalize()
    ticks = [i for i in range(len(bal)) if i == 0 or dates[i] != dates[i - 1]]
    thin = max(1, (len(ticks) + 7) // 8)
    ticks = ticks[::thin]
    ax.set_xticks(ticks)
    ax.set_xticklabels([str(bal.index[i])[5:10] for i in ticks], fontsize=8.5)
    ax.set_ylabel(ylabel)
    ax.set_title(title, fontsize=11)
    ax.margins(x=0)


def main() -> None:  # noqa: PLR0912, PLR0915 (ported verbatim from zygon's dispatch_weeks main)
    args = lib.parse_args(PLOT_ID, SCHEMA)
    p = args.p
    n = lib.load_network(args.network)

    ref = lib.load_reference(args, n)
    note = lib.reference_note(n, ref) if ref is not None else None
    if note is not None:
        ref = None
    plt = lib.style()
    days = p["days"]

    run_bal, run_load = balance(n)
    run_label = "run" if ref is not None else "network"
    rows: list[tuple[pd.DataFrame, pd.Series, str, pd.Series]] = [
        (run_bal, run_load, run_label, n.snapshot_weightings.objective)
    ]
    if ref is not None:
        ref_bal, ref_load = balance(ref)
        ref_weights = ref.snapshot_weightings.objective
        rows.insert(0, (ref_bal, ref_load, "reference", ref_weights))

    windows = read_windows(p)
    coarse = False
    if not windows:
        # a window needs enough snapshots to draw a stack. On segmented or
        # coarse grids a week holds 1-3 points, so fall back to ONE
        # full-span panel and say so in the caption. This checks INDEX
        # spacing, not the weighting, since a representative week already
        # carries hourly rows with big weightings and windows fine.
        diffs = run_load.index.to_series().diff().dropna()
        step_h = float(diffs.median().total_seconds()) / 3600 if len(diffs) else 1.0
        if days * 24 / max(step_h, 1e-9) < _MIN_HOURS_PER_WINDOW:
            coarse = True
            days = int((run_load.index[-1] - run_load.index[0]).days) + 1
            windows = [("full span", str(run_load.index[0].date()))]
        else:
            windows = pick_windows(run_load, days)

    # one shared carrier order and palette across every panel, ranked by
    # absolute energy over the windows, so the eye compares like with like
    def weight(bal: pd.DataFrame) -> pd.Series:
        sub = pd.concat([window(bal, s, days) for _, s in windows])
        return sub.abs().sum()

    w = weight(rows[-1][0])
    for bal, *_ in rows[:-1]:
        w = w.add(weight(bal), fill_value=0.0)
    order = [c for c in w.sort_values(ascending=False).index if w[c] > _NEGLIGIBLE_MW]
    if not order:
        sys.exit(
            "error: the chosen windows carry no dispatch -- check the "
            "window starts against the network's snapshot span"
        )
    # networks may carry different carrier sets (a reference runs CSP, the
    # run does not), align onto the shared order so every panel stacks
    # the same segments in the same sequence
    rows = [
        (bal.reindex(columns=order, fill_value=0.0), load, label, wt)
        for bal, load, label, wt in rows
    ]

    # fold the tail into 'other' for DRAWING only, the legend stays
    # readable on carrier-rich (sector-coupled) networks while meta numbers
    # keep every raw carrier, so the fold never moves a pin
    draw_order = order
    if len(order) > p["top"]:
        keep, rest = order[: p["top"]], order[p["top"] :]
        for bal, *_ in rows:
            bal["other"] = bal[rest].sum(axis=1)
        draw_order = [*keep, "other"]
    cols = lib.carrier_colors(n, draw_order)

    ymax = (
        max(
            max(
                float(window(b, s, days)[draw_order].clip(lower=0).sum(axis=1).max()),
                float(window(ld, s, days).max()),
            )
            for b, ld, *_ in rows
            for _, s in windows
        )
        / 1e3
    )
    ymin = (
        min(
            float(window(b, s, days)[draw_order].clip(upper=0).sum(axis=1).min())
            for b, *_ in rows
            for _, s in windows
        )
        / 1e3
    )

    # deterministic layout, the PANELS are fixed at a pleasant ~2:1 aspect
    # and the figure is sized around them. The legend gets its own
    # measured column, so a long carrier list widens the figure instead of
    # squeezing the axes (which is what autolayout negotiation did)
    nrow, ncol = len(rows), len(windows)
    entries = [house_style.label_for(c) for c in draw_order] + ["electricity load"]
    panel_w = 7.2 if ncol == 1 else 5.6
    panel_h = 2.8
    lm, rm, tb, bb = 0.8, 0.2, 0.95, 0.5  # margins + title/tick bands (in)
    ws, hs = 0.55, 0.6  # gaps between panels (in)
    grid_h = nrow * panel_h + (nrow - 1) * hs
    leg_cols = 1
    while (
        math.ceil(len(entries) / leg_cols) * 0.20 + 0.3 > grid_h + 0.4 and leg_cols < 3  # noqa: PLR2004 (ported layout constant from zygon's dispatch_weeks)
    ):
        leg_cols += 1
    leg_w = leg_cols * (0.5 + 0.068 * max(len(s) for s in entries))
    fig_w = lm + ncol * panel_w + (ncol - 1) * ws + 0.15 + leg_w + rm
    fig_h = tb + grid_h + bb

    fig = plt.figure(figsize=(fig_w, fig_h))
    fig.set_layout_engine("none")
    grid_top = 1 - tb / fig_h
    gs = fig.add_gridspec(
        nrow,
        ncol,
        left=lm / fig_w,
        right=(lm + ncol * panel_w + (ncol - 1) * ws) / fig_w,
        top=grid_top,
        bottom=bb / fig_h,
        wspace=ws / panel_w,
        hspace=hs / panel_h,
    )
    axes: list[list[Axes]] = []
    ax0 = None
    for r in range(nrow):
        axes.append([])
        for c in range(ncol):
            ax = fig.add_subplot(gs[r, c], sharey=ax0)
            ax0 = ax0 or ax
            if c > 0:
                ax.tick_params(labelleft=False)
            axes[r].append(ax)

    for col, (season, start) in enumerate(windows):
        for row, (bal, load, label, _wt) in enumerate(rows):
            wb = window(bal, start, days)
            wl = window(load, start, days)
            ylab = (f"GW -- {label}" if nrow > 1 else "GW") if col == 0 else ""
            draw(
                axes[row][col],
                wb,
                wl,
                draw_order,
                cols,
                ylab,
                f"{season}: {start} + {days} days" if row == 0 else "",
            )
            axes[row][col].set_ylim(min(ymin * 1.08, 0), ymax * 1.12)
    handles, labels = axes[0][-1].get_legend_handles_labels()
    fig.legend(
        handles,
        labels,
        loc="upper left",
        ncol=leg_cols,
        fontsize=9,
        bbox_to_anchor=((fig_w - leg_w - rm) / fig_w, grid_top + 0.02),
    )
    title = p["title"] or (
        "Hourly electricity balance, contrasting windows"
        + (" -- reference (top) vs run (bottom)" if nrow > 1 else "")
    )
    fig.suptitle(
        title,
        x=0.01,
        ha="left",
        y=1 - 0.1 / fig_h,
        va="top",
        fontsize=house_style.THEME["title_size"] - 4,
        fontweight=house_style.THEME["title_weight"],
        color=house_style.THEME["ink"],
    )

    # numbers: snapshot-weighted energy, so coarse (3h) grids read as GWh
    def wnum(
        bal: pd.DataFrame, load: pd.Series, weights: pd.Series, start: str
    ) -> dict[str, Any]:
        wb = window(bal, start, days)
        wl = window(load, start, days)
        wt = weights.reindex(wb.index).fillna(1.0)
        gwh = {
            c: round(float((wb[c] * wt).sum()) / 1e3, 2)
            for c in order
            if abs(float((wb[c] * wt).sum())) / 1e3 >= _MIN_GWH
        }
        return {
            "energy_gwh_by_carrier": gwh,
            "peak_load_gw": round(float(wl.max()) / 1e3, 3),
            "load_gwh": round(float((wl * wt).sum()) / 1e3, 2),
        }

    numbers: dict[str, Any] = {}
    for season, start in windows:
        key = season.replace(" ", "_") + f"_{start}"
        numbers[key] = {
            label: wnum(bal, load, wt, start) for bal, load, label, wt in rows
        }
    numbers["window_days"] = days

    picked = (
        ""
        if p["windows"]
        else (
            " Temporal resolution too coarse for weekly windows -- showing "
            "the full span."
            if coarse
            else " Windows auto-picked from the plotted network's load."
        )
    )
    wdesc = "; ".join(f"{lab} window from {s}" for lab, s in windows)
    caption = (
        f"Hourly electricity balance at the AC buses over {len(windows)} "
        f"{days}-day window{'s' if len(windows) > 1 else ''} -- {wdesc}"
        + ("; reference above, run below, one shared GW scale" if nrow > 1 else "")
        + ". Supply stacks upward (generators, storage discharge and "
        "power-delivering links at their electricity port), withdrawals "
        "downward (battery charging, electrolysis); dashed line = "
        "electricity load. The stack closes exactly on load in every hour."
        f"{picked} {lib.resolution_note(n)}."
    )
    if note is not None:
        caption += f" {note}."

    lib.finish(args.outdir, PLOT_ID, p, args.source, numbers, caption, fig, None)


if __name__ == "__main__":
    lib.run_card(main)
