"""Shared machinery for the plot library: loading, params, house style, output.

Every card under cards/ is a deterministic script with ONE adaptation
surface: --params (validated against the card's schema, unknown keys and
bad types error with the legal values so an agent can self-correct). Cards
never accept freehand code.

Ported from zygon's plots/_lib.py verbatim in computation and look. Not
ported: the sys.path insert and the common/workspace imports, REPO and
MODELS_DIR, baseline_solved, zygon's --baseline/--variant flags, the
`baseline:` token in resolve_network, the git rev-parse template SHA, and
resolve_baseline's manifest walk plus _cross_horizon. --source (a JSON
object the caller composes) replaces every place the original inferred
provenance from a model/workspace tree, the card never adds an absolute
path to it. --reference is now explicit: a path or 'none'. reference_note
carries zygon's cross-horizon skip check and its stderr message forward.

Card CLI contract, run under the same python that has pypsa importable:

    python -m pypsa_app.plots.cards.<card> --network PATH --source JSON \
        [--reference PATH|none] [--params JSON|@file] [--basemaps DIR] \
        --outdir DIR

The comparative cards take a SET of networks instead:

    python -m pypsa_app.plots.cards.<card> --networks PATH,PATH[,...] \
        --sources JSON(list) [--labels a,b] [--params JSON] \
        [--basemaps DIR] --outdir DIR

Exit 0 and `emitted: figure.png figure.html meta.json` on stdout on
success, exit 2 with the legal values on a --params schema error, exit 1
with one stderr line on any other failure.

Outputs (the artifact triple):
    figure.png    always (matplotlib, house style)
    figure.html   always: interactive plotly when the card provides one,
                  else a self-contained base64 embed of the png
    meta.json     always: plot_id, effective params, source (copied from
                  --source verbatim), headline numbers, caption, created.
"""

from __future__ import annotations

import argparse
import base64
import json
import logging
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, TypedDict, cast

import pandas as pd

from pypsa_app.plots import style as house_style

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping, Sequence
    from types import ModuleType

    import pypsa
    from matplotlib.figure import Figure

Params = dict[str, Any]


class Source(TypedDict, total=False):
    """Provenance the caller composes and every card copies into meta.json
    verbatim. Never inferred, never given an absolute path."""

    kind: str
    path: str
    model: str
    variant: str
    run_id: str
    fork_of: str


def _fail(message: str, code: int = 1) -> NoReturn:
    print(message, file=sys.stderr)  # noqa: T201 (the card contract's one stderr line)
    sys.exit(code)


class _ArgParser(argparse.ArgumentParser):
    """argparse.ArgumentParser whose usage errors follow the card contract:
    one stderr line, exit 1. Never argparse's default two-line usage dump
    at exit 2 (exit 2 is reserved for a --params schema error)."""

    def error(self, message: str) -> NoReturn:
        _fail(f"error: {message}")


def run_card(main: Callable[[], None]) -> None:
    """The entry point every card's `if __name__ == "__main__":` block
    calls instead of main() directly. A schema error (_fail) or a usage
    error (_ArgParser.error) already exits clean, but any other exception
    would otherwise print a full traceback: this turns it into the
    contract's one stderr line and exit 1 instead."""
    try:
        main()
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 (the contract's catch-all: one stderr line, exit 1, never a traceback)
        _fail(f"error: {e}")


# ── params ───────────────────────────────────────────────────────────────────


def refs_schema(unit: str, scope_key: str = "carrier") -> dict[str, Any]:
    """The shared SCHEMA entry for the validation-overlay param. Cards
    splice it in with their unit and scope key filled ("carrier" on
    per-carrier bar cards, "network" on the per-network comparative
    cards)."""
    scoped = (
        "that carrier's row"
        if scope_key == "carrier"
        else "that network's bar (a --labels value)"
    )
    return {
        "type": list,
        "default": [],
        "help": f'validation overlays, [{{"value": <{unit}>, "label": '
        f'"<source text>"[, "{scope_key}": ...]}}]: dashed line '
        f"+ source text, on {scoped} when scoped, axis-wide "
        "(totals) when not",
    }


_MAX_REFS = 5  # a validation overlay is an annotation, not a data series


def check_refs(
    refs: list[Any], plot_id: str, scope_key: str = "carrier"
) -> list[dict[str, Any]]:
    """Shape-check the `refs` validation-overlay param (validate_params only
    checks it is a list). Returns the normalized list. Row RESOLUTION,
    whether the named carrier/network actually shows, happens later,
    inside barh_vs/stacked_vs, where the final shown row set exists."""
    shape = f'{{"value": <number>, "label": "<source text>"[, "{scope_key}": <str>]}}'
    if len(refs) > _MAX_REFS:
        _fail(
            f"error: refs: {len(refs)} entries, a validation overlay is "
            f"an annotation, not a data series; {_MAX_REFS} max",
            code=2,
        )
    out: list[dict[str, Any]] = []
    for i, r in enumerate(refs):
        if not isinstance(r, dict):
            _fail(f"error: refs[{i}] for {plot_id} must be an object {shape}", code=2)
        for key in r:
            if key not in ("value", "label", scope_key):
                _fail(
                    f"error: refs[{i}]: unknown key '{key}'. Legal keys: "
                    f"value, label, {scope_key}",
                    code=2,
                )
        v = r.get("value")
        if not isinstance(v, int | float) or isinstance(v, bool):
            _fail(
                f"error: refs[{i}]: 'value' must be a number (the "
                "reference level in this card's plotted unit)",
                code=2,
            )
        lab = r.get("label")
        if not isinstance(lab, str) or not lab.strip():
            _fail(
                f"error: refs[{i}]: 'label' is required, the source text "
                'drawn at the line, e.g. "IEA 2023"',
                code=2,
            )
        scope = r.get(scope_key)
        if scope is not None and not isinstance(scope, str):
            _fail(f"error: refs[{i}]: '{scope_key}' must be a string", code=2)
        out.append(
            {
                "value": float(v),
                "label": lab.strip(),
                **({scope_key: scope} if scope is not None else {}),
            }
        )
    return out


def validate_params(raw: Any, schema: Mapping[str, Any], plot_id: str) -> Params:
    """Schema: {key: {"type": t, "default": d, "help": str[, "choices": [...]]}}.
    Errors name the illegal key and list what IS legal: the agent's
    self-correction surface."""
    if raw is not None and not isinstance(raw, dict):
        _fail(
            f"error: params for {plot_id} must be a JSON object, got "
            f"{type(raw).__name__}",
            code=2,
        )
    params: Params = {k: s.get("default") for k, s in schema.items()}
    legal = ", ".join(
        f"{k} ({s['type'].__name__}: {s.get('help', '')})" for k, s in schema.items()
    )
    for key, raw_value in (raw or {}).items():
        if key not in schema:
            _fail(
                f"error: unknown param '{key}' for {plot_id}. Legal params: {legal}",
                code=2,
            )
        want = schema[key]["type"]
        value = (
            float(raw_value)
            if want is float and isinstance(raw_value, int)
            else raw_value
        )
        if not isinstance(value, want):
            _fail(
                f"error: param '{key}' must be {want.__name__}, got "
                f"{type(value).__name__}",
                code=2,
            )
        choices = schema[key].get("choices")
        if choices and value not in choices:
            _fail(f"error: param '{key}' must be one of {choices}", code=2)
        params[key] = value
    return params


def _params(raw: str, schema: Mapping[str, Any], plot_id: str) -> Params:
    """--params JSON (or @file) -> validated params dict."""
    if raw.startswith("@"):
        try:
            raw = Path(raw[1:]).read_text()
        except OSError as e:
            _fail(f"error: --params file not readable: {e}", code=2)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        _fail(f"error: --params is not valid JSON: {e}", code=2)
    return validate_params(data, schema, plot_id)


def _load_source(raw: str, flag: str) -> Source:
    """--source/--source-b/one --sources entry -> the Source dict, copied
    into meta.json verbatim."""
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:
        _fail(f"error: {flag} is not valid JSON: {e}")
    if not isinstance(data, dict):
        _fail(f"error: {flag} must be a JSON object")
    return cast("Source", data)


VARIANT_RE = re.compile(r"^[a-z]+-(.+?)--")


def default_label(path: str | Path, source: Source | None = None) -> str:
    """Label for a network the caller did not name: the source's variant,
    run_id or model when present, else the `{stage}-{variant}--` artifact
    naming the harness uses for variant runs, else the file stem."""
    if source:
        for key in ("variant", "run_id", "model"):
            val = source.get(key)
            if val:
                return str(val)
    m = VARIANT_RE.match(Path(path).name)
    return m.group(1) if m else Path(path).stem


def parse_args(
    plot_id: str,
    schema: Mapping[str, Any],
    *,
    need_second_network: bool = False,
) -> argparse.Namespace:
    ap = _ArgParser(description=f"plot card: {plot_id}")
    ap.add_argument("--network", required=True, help="path to a .nc network")
    ap.add_argument(
        "--source",
        required=True,
        help="JSON object describing provenance, copied into meta.json verbatim",
    )
    if need_second_network:
        ap.add_argument(
            "--network-b",
            required=True,
            help="second network -- --network is the reference",
        )
        ap.add_argument(
            "--source-b", required=True, help="JSON object for --network-b's provenance"
        )
    ap.add_argument(
        "--params", default="{}", help="JSON object, or @path/to/params.json"
    )
    ap.add_argument(
        "--reference",
        default="none",
        help="a reference network path to compare against, or "
        "'none' to disable the comparison",
    )
    ap.add_argument(
        "--basemaps", default=None, help="directory of cached basemap json files"
    )
    ap.add_argument("--outdir", required=True)
    args = ap.parse_args()

    p = Path(args.network).resolve()
    if not p.is_file():
        _fail(f"error: network not found: {p}")
    args.network = p
    args.source = _load_source(args.source, "--source")

    if need_second_network:
        pb = Path(args.network_b).resolve()
        if not pb.is_file():
            _fail(f"error: network not found: {pb}")
        args.network_b = pb
        args.source_b = _load_source(args.source_b, "--source-b")

    args.p = _params(args.params, schema, plot_id)
    args.outdir = Path(args.outdir)
    if args.basemaps:
        house_style.set_basemap_dir(Path(args.basemaps))
    return args


def parse_multi_args(
    plot_id: str, schema: Mapping[str, Any], *, min_networks: int = 2
) -> argparse.Namespace:
    """The N-network mirror of parse_args, for the comparative cards:
    --networks (comma-separated .nc paths) with a parallel --sources (a
    JSON list, same order), optional --labels, --params, --basemaps,
    --outdir. No --reference: the set IS the comparison.

    Returns args with .p (params), .labels, .paths, .sources."""
    ap = _ArgParser(description=f"plot card: {plot_id}")
    ap.add_argument("--networks", required=True, help="comma-separated .nc paths")
    ap.add_argument(
        "--sources",
        required=True,
        help="JSON list of source objects, same order as --networks",
    )
    ap.add_argument(
        "--labels",
        default=None,
        help="comma-separated labels, same order as --networks",
    )
    ap.add_argument(
        "--params", default="{}", help="JSON object, or @path/to/params.json"
    )
    ap.add_argument(
        "--basemaps", default=None, help="directory of cached basemap json files"
    )
    ap.add_argument("--outdir", required=True)
    args = ap.parse_args()
    args.p = _params(args.params, schema, plot_id)
    args.outdir = Path(args.outdir)
    if args.basemaps:
        house_style.set_basemap_dir(Path(args.basemaps))

    entries = [s.strip() for s in args.networks.split(",") if s.strip()]
    if len(entries) < min_networks:
        _fail(
            f"error: --networks needs at least {min_networks} networks "
            f"(got {len(entries)})"
        )
    paths = []
    for e in entries:
        p = Path(e).resolve()
        if not p.is_file():
            _fail(f"error: network not found: {p}")
        paths.append(p)

    try:
        sources_raw = json.loads(args.sources)
    except json.JSONDecodeError as e:
        _fail(f"error: --sources is not valid JSON: {e}")
    if not isinstance(sources_raw, list) or len(sources_raw) != len(paths):
        _fail(
            f"error: --sources needs a JSON list of {len(paths)} objects, "
            "same order as --networks"
        )
    sources = cast("list[Source]", sources_raw)

    args.paths = paths
    args.sources = sources
    args.labels = (
        [s.strip() for s in args.labels.split(",")]
        if args.labels
        else [default_label(p, m) for p, m in zip(paths, sources, strict=True)]
    )
    if len(args.labels) != len(args.paths):
        _fail(f"error: {len(args.labels)} labels for {len(args.paths)} networks")
    if len(set(args.labels)) != len(args.labels):
        _fail(f"error: labels not unique: {args.labels} -- pass --labels")
    return args


# ── loading ──────────────────────────────────────────────────────────────────


def load_network(path: Path) -> pypsa.Network:
    import pypsa  # noqa: PLC0415 (deferred: a bad --params/--source fails before paying pypsa's import cost)

    logging.getLogger("pypsa").setLevel(logging.ERROR)
    return pypsa.Network(str(path))


def load_reference(
    args: argparse.Namespace,
    n: pypsa.Network,  # noqa: ARG001 (kept for parity with reference_note, the compatibility check the card runs on the result)
) -> pypsa.Network | None:
    """Load the --reference network, or None when the flag is 'none' or
    absent. Compatibility with `n` (snapshot span, investment periods) is
    checked separately by reference_note."""
    ref = getattr(args, "reference", "none") or "none"
    if ref == "none":
        return None
    p = Path(ref).resolve()
    if not p.is_file():
        _fail(f"error: --reference not found: {p}")
    return load_network(p)


def reference_note(n: pypsa.Network, ref: pypsa.Network) -> str | None:
    """Why the run/reference comparison is skipped, or None to proceed.
    Skips when snapshot counts, first/last snapshots, or investment periods
    differ: the reference is then a different study year, not the status
    quo, and the delta would conflate the horizon change with the
    intervention."""
    skip = (
        len(n.snapshots) != len(ref.snapshots)
        or list(n.snapshots[:1]) != list(ref.snapshots[:1])
        or list(n.snapshots[-1:]) != list(ref.snapshots[-1:])
        or list(n.investment_periods) != list(ref.investment_periods)
    )
    if not skip:
        return None
    note = (
        "reference: run and reference solve different planning horizons "
        "/ snapshot spans — house comparison skipped (--reference "
        "<path> to force one)"
    )
    print(note, file=sys.stderr)  # noqa: T201 (the card contract's stderr note for a skipped comparison)
    return note


# ── house style + output ─────────────────────────────────────────────────────
# All looks live in style.py (vendored design handoff): rcParams, the
# semantic carrier palette, the bullet comparison mark, the map ground.
# Cards stay about DATA. A card that styles by hand is off-house.


def style() -> ModuleType:
    import matplotlib as mpl  # noqa: PLC0415 (must run before pyplot is ever imported anywhere in the process)

    mpl.use("Agg")
    import matplotlib.pyplot as plt  # noqa: PLC0415 (deferred until the backend above is set)

    house_style.apply()
    plt.rcParams.update(
        {
            "figure.figsize": (9, 4.8),
            "figure.dpi": 110,
            "figure.autolayout": True,
        }
    )
    return plt


def carrier_colors(
    n: pypsa.Network,  # noqa: ARG001 (unused, kept for call-site symmetry with the network every card already has in hand)
    carriers: Iterable[str],
) -> dict[str, str]:
    """House rule: tech colors ALWAYS come from the semantic palette
    (style.color_for), never hardcoded, never the model's tech_colors
    YAML."""
    return {c: house_style.color_for(c) for c in carriers}


def suptitle(fig: Figure, title: str) -> None:
    """House figure title for multi-panel cards: left-aligned, weight 600.
    Replaces autolayout with an explicit tight_layout that reserves
    headroom (plain tight_layout ignores suptitles)."""
    t = house_style.THEME
    fig.suptitle(
        title,
        x=0.01,
        ha="left",
        y=0.98,
        fontsize=t["title_size"] - 4,
        fontweight=t["title_weight"],
        color=t["ink"],
    )
    fig.set_layout_engine("none")
    fig.tight_layout(rect=(0, 0, 1, 0.92))


def resolution_note(n: pypsa.Network) -> str:
    """Honesty suffix for captions: what temporal coarseness the reader is
    looking at."""
    w = n.snapshot_weightings.objective
    step = float(w.mean()) if len(w) else 0
    return (
        f"{len(n.snapshots)} snapshots, mean step {step:.0f}h — values "
        "at model resolution"
    )


def onshore_regions(nc_path: Path, n: pypsa.Network) -> dict[str, list[Any]] | None:
    """The model-seen onshore regions (per-bus Voronoi cells) backing a
    network, keyed per node: walk up from the .nc to the model tree root
    (the first parent holding resources/), glob
    resources/**/regions_onshore*.geojson and return {node: [exterior
    rings]} from the file whose feature names match the network's AC bus
    names (exact match preferred, a coarser network's node set is a subset
    of a finer one's, MultiPolygon nodes carry several rings). None when
    nothing matches. This is exactly the project workdir layout:
    resources/ sits next to the run's networks.

    AC only, never the full AC/DC transmission-node set: onshore regions
    are drawn per AC bus (DC buses, HVDC converter stations, carry no
    region of their own), matching zygon's call sites."""
    root = None
    for parent in Path(nc_path).resolve().parents:
        if (parent / "resources").is_dir():
            root = parent
            break
    if root is None:
        return None
    want = {str(b) for b in n.buses.index[n.buses.carrier == "AC"]}
    best: dict[str, list[Any]] | None = None
    for gj in sorted(root.glob("resources/**/regions_onshore*.geojson")):
        try:
            data = json.loads(gj.read_text())
        except (OSError, ValueError):
            continue
        feats = data.get("features") or []
        by_name = {str((ft.get("properties") or {}).get("name")): ft for ft in feats}
        if not want <= set(by_name):
            continue
        mapping: dict[str, list[Any]] = {}
        for name in sorted(want):
            geom = by_name[name].get("geometry") or {}
            if geom.get("type") == "Polygon":
                mapping[name] = [geom["coordinates"][0]]
            elif geom.get("type") == "MultiPolygon":
                mapping[name] = [part[0] for part in geom["coordinates"]]
        if set(by_name) == want:
            return mapping
        best = best if best is not None else mapping
    return best


def finish(  # noqa: PLR0913, PLR0917 (matches the documented finish interface)
    outdir: Path,
    plot_id: str,
    params: Params,
    source: Source,
    numbers: Mapping[str, Any],
    caption: str,
    mpl_fig: Figure,
    plotly_fig: Any | None = None,
) -> None:
    """Write the artifact triple, print the emitted file names."""
    outdir.mkdir(parents=True, exist_ok=True)
    png = outdir / "figure.png"
    mpl_fig.savefig(png)  # dpi from savefig.dpi (house style: 200)
    html = outdir / "figure.html"
    wrote_html = False
    if plotly_fig is not None:
        try:
            plotly_fig.write_html(str(html), include_plotlyjs=True)
            wrote_html = True
        except Exception as e:  # noqa: BLE001 (plotly's write path can raise almost anything; the triple stays unconditional either way)
            print(  # noqa: T201 (the card contract's stderr note for a plotly write failure)
                f"note: interactive figure.html failed ({e}), falling back to static",
                file=sys.stderr,
            )
    if not wrote_html:
        # static fallback: the triple is the contract for every card, so
        # cards without a plotly rendering embed the png (base64,
        # self-contained, iframe-able like the interactive one)
        b64 = base64.b64encode(png.read_bytes()).decode("ascii")
        html.write_text(
            "<!doctype html><html><head><meta charset='utf-8'>"
            f"<title>{plot_id}</title></head>"
            "<body style='margin:0;background:#fff'>"
            f"<img src='data:image/png;base64,{b64}' "
            "style='max-width:100%;display:block;margin:auto'>"
            "</body></html>"
        )
    meta = {
        "plot_id": plot_id,
        "params": params,
        "source": source,
        "numbers": numbers,
        "caption": caption,
        "created": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    (outdir / "meta.json").write_text(json.dumps(meta, indent=2))
    print("emitted: figure.png figure.html meta.json")  # noqa: T201 (the card contract's required stdout line)


def try_plotly() -> ModuleType | None:
    try:
        import plotly.graph_objects as go  # noqa: PLC0415 (optional dependency, probed lazily so a card without plotly still renders)
    except ImportError:
        return None
    return cast("ModuleType", go)


def barh_vs(  # noqa: PLR0912, PLR0913, PLR0915, PLR0917 (matches the documented barh_vs interface, ported from zygon)
    plt: ModuleType,
    run_vals: Mapping[str, float],
    ref_vals: Mapping[str, float] | None,
    colors: Mapping[str, str],
    xlabel: str,
    title: str,
    run_label: str = "run",
    ref_label: str = "reference",
    fmt: str = "{:,.1f}",
    refs: list[dict[str, Any]] | None = None,
) -> tuple[Figure, Any | None, dict[str, float] | None]:
    """The house bar figure. With ref_vals it renders the bullet mark:
    filled bar = run, vertical tick = reference, signed deltas labelled in
    the delta color. Without ref_vals: plain bars with value labels at the
    tips. refs (see check_refs) overlays validation references: dashed
    tick on the named carrier's row, axis-wide dashed line when unscoped.
    Returns (fig, plotly_fig|None, deltas)."""
    names = (
        list(run_vals)
        if ref_vals is None
        else sorted(
            set(run_vals) | set(ref_vals),
            key=lambda c: -max(abs(run_vals.get(c, 0)), abs(ref_vals.get(c, 0))),
        )
    )
    rv = [run_vals.get(c, 0.0) for c in names]
    cv = [colors.get(c, house_style.color_for(c)) for c in names]
    disp = [house_style.label_for(c) for c in names]  # figure text only --
    # data keys (run_vals/deltas) stay raw
    fig, ax = plt.subplots(figsize=(9, 0.46 * max(len(names), 5) + 1.6))
    y = list(range(len(names)))[::-1]
    deltas: dict[str, float] | None = None
    if ref_vals is None:
        ax.barh(y, rv, height=0.52, color=cv, zorder=3)
        ax.set_yticks(y, disp)
        ax.axvline(0, color=house_style.THEME["zero"], lw=1.4, zorder=5)
        span = max([abs(v) for v in rv] + [1e-9])
        for yi, v in zip(y, rv, strict=True):
            ha, off = ("right", -span * 0.012) if v < 0 else ("left", span * 0.012)
            ax.annotate(
                fmt.format(v),
                (v + off, yi),
                ha=ha,
                va="center",
                color=house_style.THEME["ink"],
                fontsize=9.5,
                fontweight=600,
            )
        ax.margins(x=0.14)
    else:
        bv = [ref_vals.get(c, 0.0) for c in names]
        house_style.bullet_barh(ax, disp, rv, bv, cv)
        deltas = {
            c: round(run_vals.get(c, 0.0) - ref_vals.get(c, 0.0), 3) for c in names
        }
        ax.legend(
            handles=[
                house_style.Patch(
                    facecolor=house_style.THEME["faint"], label=run_label
                ),
                house_style.Line2D(
                    [],
                    [],
                    marker="|",
                    ls="none",
                    markersize=11,
                    markeredgewidth=2.2,
                    color=house_style.THEME["reference"],
                    label=ref_label,
                ),
            ],
            loc="lower right",
        )
    ref_items: list[dict[str, Any]] = []
    for r in refs or []:
        c = r.get("carrier")
        if c is None:
            ref_items.append({**r, "pos": None})
        elif c in names:
            ref_items.append({**r, "pos": y[names.index(c)]})
        else:
            _fail(
                f"error: refs: carrier '{c}' is not a shown row. Shown "
                f"(raw names): {', '.join(names)}. If it exists in the "
                "network it may be filtered by this card's top/min "
                "params, raise them, or drop 'carrier' for an axis-wide "
                "reference line.",
                code=2,
            )
    if ref_items:
        house_style.ref_lines(ax, ref_items, orient="h", fmt=fmt)
    ax.set_xlabel(xlabel)
    ax.set_title(title)

    go, pfig = try_plotly(), None
    if go:
        bars = []
        if ref_vals is not None:
            bars.append(
                go.Bar(
                    name=ref_label,
                    y=disp,
                    x=[ref_vals.get(c, 0.0) for c in names],
                    orientation="h",
                    marker_color=house_style.THEME["reference"],
                    opacity=0.55,
                )
            )
        bars.append(
            go.Bar(
                name=run_label if ref_vals is not None else "",
                y=disp,
                x=rv,
                orientation="h",
                marker_color=cv,
            )
        )
        pfig = go.Figure(bars)
        pfig.update_layout(
            barmode="group",
            title=title,
            xaxis_title=xlabel,
            yaxis={"autorange": "reversed"},
            template="plotly_white",
            height=30 * max(len(names), 5) + 130,
        )
        line = {"color": house_style.THEME["ref"], "dash": "dash", "width": 1.6}
        font = {"color": house_style.THEME["ref"], "size": 10}
        for it in ref_items:
            v, txt = it["value"], f"{it['label']}: {fmt.format(it['value'])}"
            if it["pos"] is None:
                pfig.add_shape(
                    type="line", x0=v, x1=v, yref="paper", y0=0, y1=1, line=line
                )
                pfig.add_annotation(
                    x=v,
                    yref="paper",
                    y=1.0,
                    text=txt,
                    showarrow=False,
                    yshift=4,
                    font=font,
                )
            else:
                # plotly's category y-axis reads numbers as indices into
                # disp order (= names order), mpl y is that index reversed
                idx = len(names) - 1 - it["pos"]
                pfig.add_shape(
                    type="line", x0=v, x1=v, y0=idx - 0.4, y1=idx + 0.4, line=line
                )
                pfig.add_annotation(
                    x=v, y=idx - 0.4, text=txt, showarrow=False, yshift=4, font=font
                )
    return fig, pfig, deltas


def stacked_vs(  # noqa: PLR0912, PLR0913, PLR0917 (matches the documented stacked_vs interface, ported from zygon)
    plt: ModuleType,
    series: Mapping[str, Mapping[str, float]],
    labels: Sequence[str],
    colors: Mapping[str, str],
    ylabel: str,
    title: str,
    fmt: str = "{:,.1f}",
    top: int | None = None,
    totals: list[float] | None = None,
    marks: list[float | None] | None = None,
    mark_label: str = "",
    refs: list[dict[str, Any]] | None = None,
) -> tuple[Figure, Any | None, list[float], dict[str, dict[str, float]]]:
    """The house N-network figure: ONE stacked bar per network, carriers as
    the segments (the comparative series). Carriers are ordered by their
    largest magnitude anywhere in the set, biggest at the bottom of every
    stack, so the eye compares like with like, and everything past `top`
    folds into 'other'. Deltas are measured against labels[0].

    refs (see check_refs) overlays validation references: dashed segment
    over the named network's bar (scope key "network" = a label), a full-
    width dashed line when unscoped, the cap `marks` system's dashed
    sibling.

    series: {label: {carrier: value}}. Returns
    (fig, plotly_fig|None, totals, deltas)."""
    work = {lab: dict(series[lab]) for lab in labels}
    order = sorted(
        {c for v in work.values() for c in v},
        key=lambda c: -max(abs(work[lab].get(c, 0.0)) for lab in labels),
    )
    if top is not None and len(order) > top:
        keep, rest = order[:top], order[top:]
        for lab in labels:
            v = work[lab]
            other = v.get("other", 0.0) + sum(v.pop(c, 0.0) for c in rest)
            work[lab] = {c: v[c] for c in keep if c in v}
            if other:
                work[lab]["other"] = other
        order = keep + (["other"] if "other" not in keep else [])
    all_colors = dict(colors)
    all_colors.setdefault("other", house_style.color_for("other"))

    if totals is None:
        totals = [sum(work[lab].get(c, 0.0) for c in order) for lab in labels]
    # the carrier legend sits outside the axes and autolayout gives it the
    # room it asks for, so the figure grows with the longest carrier name,
    # keeping the bars themselves at a readable width
    legend_in = 0.9 + 0.062 * max(len(str(c)) for c in order)
    width = max(8.0, 1.5 * len(labels) + 2.6 + legend_in)
    fig, ax = plt.subplots(figsize=(width, 5.4))
    house_style.stacked_bars(
        ax,
        labels,
        work,
        order,
        all_colors,
        unit=ylabel,
        totals=totals,
        marks=marks,
        mark_label=mark_label,
        fmt=fmt,
        label_width_in=(width - legend_in - 1.4) / len(labels),
    )
    ref_items: list[dict[str, Any]] = []
    for r in refs or []:
        net = r.get("network")
        if net is None:
            ref_items.append({**r, "pos": None})
        elif net in labels:
            ref_items.append({**r, "pos": labels.index(net)})
        else:
            _fail(
                f"error: refs: network '{net}' is not one of this "
                f"figure's network labels: {', '.join(labels)} -- refs "
                "target the --labels values.",
                code=2,
            )
    if ref_items:
        house_style.ref_lines(ax, ref_items, orient="v", fmt=fmt)
    ax.set_title(title)

    go, pfig = try_plotly(), None
    if go:
        pfig = go.Figure(
            [
                go.Bar(
                    name=house_style.label_for(c),
                    x=labels,
                    y=[work[lab].get(c, 0.0) for lab in labels],
                    marker_color=all_colors.get(c, house_style.color_for(c)),
                )
                for c in order[::-1]
            ]
        )
        pfig.update_layout(
            barmode="relative",
            title=title,
            yaxis_title=ylabel,
            template="plotly_white",
            height=520,
        )
        line = {"color": house_style.THEME["ref"], "dash": "dash", "width": 1.6}
        font = {"color": house_style.THEME["ref"], "size": 10}
        for it in ref_items:
            v, txt = it["value"], f"{it['label']}: {fmt.format(it['value'])}"
            if it["pos"] is None:
                pfig.add_shape(
                    type="line", xref="paper", x0=0, x1=1, y0=v, y1=v, line=line
                )
                pfig.add_annotation(
                    xref="paper",
                    x=0.01,
                    y=v,
                    text=txt,
                    showarrow=False,
                    yshift=6,
                    font=font,
                )
            else:
                # numeric x on the category axis = index into labels order
                i = it["pos"]
                pfig.add_shape(
                    type="line", x0=i - 0.34, x1=i + 0.34, y0=v, y1=v, line=line
                )
                pfig.add_annotation(
                    x=i, y=v, text=txt, showarrow=False, yshift=6, font=font
                )

    ref = labels[0]
    deltas = {
        lab: {c: round(work[lab].get(c, 0.0) - work[ref].get(c, 0.0), 3) for c in order}
        for lab in labels[1:]
    }
    return fig, pfig, totals, deltas


_NEGLIGIBLE = 1e-3  # deltas/capacities below this round to nothing in a figure


def movers(
    deltas: Mapping[str, Mapping[str, float]],
    unit: str,
    k: int = 4,
    fmt: str = "{:+,.1f}",
) -> str:
    """Caption line for a comparative card: the largest per-carrier changes
    across its delta table, biggest first."""
    moved = [
        (lab, c, d)
        for lab, dd in deltas.items()
        for c, d in dd.items()
        if abs(d) > _NEGLIGIBLE
    ]
    moved.sort(key=lambda t: -abs(t[2]))
    return (
        ", ".join(
            f"{house_style.label_for(c)} {fmt.format(d)} {unit} ({lab})"
            for lab, c, d in moved[:k]
        )
        or "none above threshold"
    )


# ── shared network readings ──────────────────────────────────────────────────


def total_load(n: pypsa.Network) -> tuple[pd.Series, pd.DataFrame]:
    """Total load per snapshot (MW), static + time-varying, and the per-
    carrier split. Works for electricity-only and sector-coupled
    networks."""
    dyn = n.loads_t.p_set
    frames: dict[str, list[pd.Series]] = {}
    for name in n.loads.index:
        series = (
            dyn[name]
            if name in dyn.columns
            else pd.Series(n.loads.loc[name, "p_set"], index=n.snapshots)
        )
        carrier = n.loads.loc[name, "carrier"] if "carrier" in n.loads else "load"
        carrier = carrier if isinstance(carrier, str) and carrier else "load"
        frames.setdefault(carrier, []).append(series)
    by_carrier = pd.DataFrame(
        {c: pd.concat(s, axis=1).sum(axis=1) for c, s in frames.items()}
    )
    return by_carrier.sum(axis=1), by_carrier


def energy_twh(series: pd.DataFrame | pd.Series, n: pypsa.Network) -> Any:
    """MW series -> TWh over the (weighted) modelled year."""
    return float((series * n.snapshot_weightings.objective).sum()) / 1e6


ELEC_BUS_CARRIERS = ("AC", "DC", "low voltage")


def elec_buses(n: pypsa.Network) -> set[str]:
    """Electricity buses. Sector-coupled networks (eur) model fuel supply as
    generators on gas/oil/biomass buses with absurd p_nom, power-sector
    readings must exclude them. Electricity-only networks are
    unaffected."""
    return set(n.buses.index[n.buses.carrier.isin(ELEC_BUS_CARRIERS)])


def transmission_nodes(n: pypsa.Network) -> tuple[pd.DataFrame, dict[str, str]]:
    """The map's bus set: transmission-level buses only. Eur sector
    networks co-locate a "low voltage" distribution bus with every AC bus,
    plotting both doubles the bus count on identical coordinates. Returns
    (nodes, to_node): nodes = the AC/DC bus frame, to_node maps EVERY
    electricity bus onto its transmission node (via the `location` column
    when the model carries one, else itself)."""
    nodes = n.buses[n.buses.carrier.isin(("AC", "DC"))]
    to_node: dict[str, str] = {}
    for b in elec_buses(n):
        loc = n.buses.loc[b, "location"] if "location" in n.buses else b
        to_node[b] = loc if loc in nodes.index else b
    return nodes, to_node


# load-shedding pseudo-generators: fictional capacity the solver may buy at
# absurd cost, not fleet. NEVER surfaces in a figure (capacity, energy,
# assumptions alike)
PSEUDO_CARRIERS = ("load", "load shedding")

# link families that move or consume electricity rather than generate it --
# kept out of the fleet reading so distribution, V2G or a (reversed-port)
# heat pump never dwarfs the actual plants at a node
_FLEET_LINK_EXCLUDE_SUBSTR = (
    "distribution grid",
    "v2g",
    "charger",
    "discharger",
    "heat pump",
)


def fleet_link_excluded(carrier: str) -> bool:
    if carrier == "DC":
        return True
    low = str(carrier).lower()
    return any(s in low for s in _FLEET_LINK_EXCLUDE_SUBSTR)


def fleet_gw_by_node(
    n: pypsa.Network, *, optimised: bool = True
) -> dict[str, dict[str, float]]:
    """{node: {carrier: GW}} of the fleet attached to each transmission
    node: generators + storage_units on any electricity bus (rolled up to
    the node) plus power-DELIVERING links (OCGT/CCGT/CHP/fuel cell/...) at
    their elec-side output port, p_nom * that port's efficiency. Sector-
    coupled networks model thermal plants as links, so a generators-only
    reading would miss the entire gas fleet. Load-shedding pseudo-
    generators are dropped, fictional capacity is not fleet."""
    nodes, to_node = transmission_nodes(n)
    out: dict[str, dict[str, float]] = {b: {} for b in nodes.index}

    def add(node: str, carrier: str, gw: float) -> None:
        if node in out and gw > 0:
            out[node][carrier] = out[node].get(carrier, 0.0) + float(gw)

    for comp in ("generators", "storage_units"):
        df = getattr(n, comp)
        if df.empty or "bus" not in df:
            continue
        col = (
            "p_nom_opt"
            if optimised and "p_nom_opt" in df and df["p_nom_opt"].notna().any()
            else "p_nom"
        )
        keep = df[df.bus.isin(to_node) & ~df.carrier.isin(PSEUDO_CARRIERS)]
        grouped = keep.groupby(["bus", "carrier"])[col]
        for (bus, carrier), gw in (grouped.sum() / 1e3).items():
            add(to_node[bus], carrier, gw)

    lk = n.links
    if not lk.empty:
        col = (
            "p_nom_opt"
            if optimised and "p_nom_opt" in lk and lk["p_nom_opt"].notna().any()
            else "p_nom"
        )
        ports = [c[3:] for c in lk.columns if c.startswith("bus") and c != "bus0"]
        for _name, row in lk.iterrows():
            carrier = row.get("carrier") or "link"
            if fleet_link_excluded(carrier):
                continue
            for i in ports:
                bus = row.get(f"bus{i}")
                if bus in to_node:
                    eff = row.get("efficiency" if i == "1" else f"efficiency{i}")
                    eff = 1.0 if eff is None or pd.isna(eff) else float(eff)
                    add(to_node[bus], carrier, float(row[col]) * eff / 1e3)
    return out


def capacity_gw(
    n: pypsa.Network, *, optimised: bool = True, sector: str = "power"
) -> dict[str, float]:
    """{carrier: GW} across generators + storage_units. Uses p_nom_opt when
    solved, p_nom otherwise. sector='power' keeps only units on
    electricity buses, 'all' is the raw component sum."""
    out: dict[str, float] = {}
    keep = elec_buses(n) if sector == "power" else None
    for comp in ("generators", "storage_units"):
        df = getattr(n, comp)
        if df.empty:
            continue
        if keep is not None and "bus" in df:
            df = df[df.bus.isin(keep)]
        df = df[~df.carrier.isin(PSEUDO_CARRIERS)]
        col = (
            "p_nom_opt"
            if optimised and "p_nom_opt" in df and df["p_nom_opt"].notna().any()
            else "p_nom"
        )
        out = _acc(out, df.groupby("carrier")[col].sum() / 1e3)
    return {
        k: round(v, 3)
        for k, v in sorted(out.items(), key=lambda kv: -kv[1])
        if v > _NEGLIGIBLE
    }


def _acc(acc: dict[str, float], series: pd.Series) -> dict[str, float]:
    for k, v in series.items():
        acc[k] = acc.get(k, 0.0) + float(v)
    return acc
