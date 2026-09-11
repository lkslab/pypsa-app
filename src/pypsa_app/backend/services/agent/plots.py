"""Render a plot card into a session's figures dir.

A card is a deterministic subprocess (`pypsa_app.plots.cards.<plot_id>`, the
CLI contract in `plots/lib.py`): this module resolves the networks the card
reads from caller-supplied `FigureSource`s (one of the session's bundle runs,
or a workdir file), shells the card out in the shape the card takes (one
network with an optional reference, a pair, or a labelled set), and turns
its `meta.json` into a `RenderedFigure` the back-channel routes hand back to
the agent. Nothing here picks a comparison on its own: the dispatch names
every network a figure reads.
"""

from __future__ import annotations

import importlib.resources
import json
import os
import shutil
import sys
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import Run
from pypsa_app.backend.process.command import CommandTimeoutError, run_command
from pypsa_app.backend.schemas.agent import FigureSource, RenderedFigure
from pypsa_app.backend.services.agent.bundle import bundle_run_network
from pypsa_app.backend.services.agent.figures import (
    INDEX_DIR_RE,
    next_figure_index,
)
from pypsa_app.backend.services.project_workdir import (
    ensure_session_dir,
    project_dir,
    resolve_workdir_file,
    session_dir,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.validation import InvalidPathError

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

RENDER_TIMEOUT_S = 300

# Cards that read a labelled set of networks (`--networks`), the first being
# the reference every delta is measured against.
SET_CARDS: frozenset[str] = frozenset(
    {
        "compare_scenarios",
        "compare_capacity_mix",
        "compare_demand_breakdown",
        "compare_energy_balance",
        "compare_system_cost",
        "compare_emissions",
        "pathway_expansion",
    }
)
# Set cards that render from a single network too.
_SINGLE_OK_SET_CARDS: frozenset[str] = frozenset({"pathway_expansion"})
# Cards that read exactly two networks (`--network` the reference,
# `--network-b` the run).
PAIR_CARDS: frozenset[str] = frozenset({"compare_runs"})


class PlotError(DomainError):
    """A card could not be rendered. Client-facing, never carries a host path."""

    status_code = 422


def _card_ids() -> frozenset[str]:
    import pypsa_app.plots.cards as cards_pkg  # noqa: PLC0415 (only needed to list its contents)

    return frozenset(
        entry.name[:-3]
        for entry in importlib.resources.files(cards_pkg).iterdir()
        if entry.name.endswith(".py") and not entry.name.startswith("_")
    )


CARD_IDS: frozenset[str] = _card_ids()


def cards_index() -> str:
    """The plot library's README, the plotter tool's routing table."""
    return importlib.resources.files("pypsa_app.plots").joinpath("INDEX.md").read_text()


@dataclass(frozen=True)
class ResolvedSource:
    """One network a card reads: where it is, what meta.json records, and
    the label a set card shows for it."""

    path: Path
    meta: dict[str, Any]
    label: str


def _resolve_source(
    db: Session, project: Project, session_id: uuid.UUID, source: FigureSource
) -> ResolvedSource:
    """A source resolved to an absolute path plus its path-free provenance."""
    if source.kind == "run":
        if source.run_id is None:
            msg = "run source needs a run_id"
            raise PlotError(msg)
        run = db.get(Run, source.run_id)
        if run is None or run.agent_session_id != session_id:
            msg = f"run {source.run_id} is not one of this session's runs"
            raise PlotError(msg)
        network = bundle_run_network(db, run)
        if network is None:
            msg = f"run {source.run_id} has no network yet (status {run.status.value})"
            raise PlotError(msg)
        path = resolve_workdir_file(project, network.network_path)
        meta = {
            "kind": "run",
            "run_id": str(run.id),
            "scenario": network.scenario,
            "path": network.network_path,
        }
        return ResolvedSource(
            path=path, meta=meta, label=source.label or network.scenario
        )
    if source.path is None:
        msg = "network source needs a path"
        raise PlotError(msg)
    try:
        path = resolve_workdir_file(project, source.path)
    except InvalidPathError as exc:
        msg = f"network file not found: {source.path}"
        raise PlotError(msg) from exc
    stem = source.path.rsplit("/", 1)[-1].rsplit(".", 1)[0]
    return ResolvedSource(
        path=path,
        meta={"kind": "network", "path": source.path},
        label=source.label or stem,
    )


def _strip_workdir_prefix(message: str, root: Path) -> str:
    """Drop the workdir's absolute path from a card's error message."""
    root_str = str(root)
    return message.replace(root_str + os.sep, "").replace(root_str, "")


_MAX_INDEX_CLAIM_ATTEMPTS = 50


def _claim_figure_dir(
    project: Project, session_id: uuid.UUID, dir_name: str
) -> tuple[int, Path]:
    """Reserve a fresh `<index>-<dir_name>` dir under the session's figures.

    Two concurrent renders can read the same next index before either one
    creates its dir. `exist_ok=False` turns that race into a retry against a
    freshly computed index instead of two renders sharing, and overwriting,
    one dir.
    """
    figures_dir = ensure_session_dir(project, session_id) / "figures"
    for _ in range(_MAX_INDEX_CLAIM_ATTEMPTS):
        index = next_figure_index(project, session_id)
        outdir = figures_dir / f"{index}-{dir_name}"
        try:
            outdir.mkdir(parents=True, exist_ok=False)
        except FileExistsError:
            continue
        return index, outdir
    msg = "could not claim a figure output directory, too much contention"
    raise PlotError(msg)


def _shape_args(
    plot_id: str,
    params: dict[str, Any],
    sources: list[ResolvedSource],
    reference: ResolvedSource | None,
) -> list[str]:
    """The card's network arguments in the shape it takes, or a `PlotError`
    naming the shape so a caller can correct the dispatch."""
    if plot_id in SET_CARDS:
        minimum = 1 if plot_id in _SINGLE_OK_SET_CARDS else 2
        if len(sources) < minimum or reference is not None:
            msg = (
                f"{plot_id} takes {'one' if minimum == 1 else 'two'} or more "
                "sources and no reference; the first source is the reference"
            )
            raise PlotError(msg)
        return [
            "--networks",
            ",".join(str(s.path) for s in sources),
            "--sources",
            json.dumps([s.meta for s in sources]),
            "--labels",
            ",".join(s.label for s in sources),
        ]
    if plot_id in PAIR_CARDS:
        if len(sources) != 2 or reference is not None:  # noqa: PLR2004 (a pair)
            msg = (
                f"{plot_id} takes exactly two sources and no reference; "
                "the first is the reference"
            )
            raise PlotError(msg)
        params.setdefault("label_a", sources[0].label)
        params.setdefault("label_b", sources[1].label)
        return [
            "--network",
            str(sources[0].path),
            "--source",
            json.dumps(sources[0].meta),
            "--network-b",
            str(sources[1].path),
            "--source-b",
            json.dumps(sources[1].meta),
        ]
    if len(sources) != 1:
        msg = f"{plot_id} takes exactly one source, with an optional reference"
        raise PlotError(msg)
    return [
        "--network",
        str(sources[0].path),
        "--source",
        json.dumps(sources[0].meta),
        "--reference",
        str(reference.path) if reference is not None else "none",
    ]


def render_figure(  # noqa: PLR0913 (the render call's full parameter set)
    db: Session,
    project: Project,
    session_id: uuid.UUID,
    *,
    plot_id: str,
    params: dict[str, Any],
    sources: list[FigureSource],
    reference: FigureSource | None = None,
    slug: str | None = None,
) -> RenderedFigure:
    """Shell out to one plot card, storing its triple under the session dir."""
    if plot_id not in CARD_IDS:
        legal = ", ".join(sorted(CARD_IDS))
        msg = f"unknown plot_id '{plot_id}'. Legal cards: {legal}"
        raise PlotError(msg)
    if not sources:
        msg = "a figure needs at least one source"
        raise PlotError(msg)

    resolved = [_resolve_source(db, project, session_id, s) for s in sources]
    resolved_reference = (
        _resolve_source(db, project, session_id, reference)
        if reference is not None
        else None
    )
    params = dict(params)
    shape = _shape_args(plot_id, params, resolved, resolved_reference)

    dir_name = slug or plot_id
    index, outdir = _claim_figure_dir(project, session_id, dir_name)

    root = project_dir(project)
    cmd = [
        sys.executable,
        "-m",
        f"pypsa_app.plots.cards.{plot_id}",
        *shape,
        "--params",
        json.dumps(params),
        "--outdir",
        str(outdir),
    ]
    basemaps_dir = settings.knowledge_path / "basemaps"
    if basemaps_dir.is_dir():
        cmd += ["--basemaps", str(basemaps_dir)]

    try:
        result = run_command(
            cmd,
            cwd=root,
            timeout=RENDER_TIMEOUT_S,
            env={"MPLBACKEND": "Agg"},
            check=False,
        )
    except CommandTimeoutError as exc:
        shutil.rmtree(outdir, ignore_errors=True)
        msg = f"card {plot_id} timed out after {RENDER_TIMEOUT_S}s"
        raise PlotError(msg) from exc

    if result.returncode != 0:
        shutil.rmtree(outdir, ignore_errors=True)
        lines = [line for line in result.stderr.splitlines() if line.strip()]
        message = (
            lines[-1] if lines else f"card {plot_id} failed (exit {result.returncode})"
        )
        raise PlotError(_strip_workdir_prefix(message, root))

    try:
        meta = json.loads((outdir / "meta.json").read_text())
    except (OSError, json.JSONDecodeError) as exc:
        shutil.rmtree(outdir, ignore_errors=True)
        msg = f"card {plot_id} did not produce a usable meta.json"
        raise PlotError(msg) from exc

    return _rendered_from_meta(f"{index}-{dir_name}", meta, plot_id)


def _rendered_from_meta(
    dir_name: str, meta: dict[str, Any], plot_id: str
) -> RenderedFigure:
    """A rendered card's `meta.json` as the figure the agent is handed."""
    return RenderedFigure(
        figure_id=f"{dir_name}/figure.png",
        interactive_id=f"{dir_name}/figure.html",
        name=plot_id,
        caption=meta.get("caption", ""),
        plot_id=meta.get("plot_id", plot_id),
        params=meta.get("params", {}),
        numbers=meta.get("numbers", {}),
        source=meta.get("source", {}),
    )


def list_rendered_figures(
    project: Project, session_id: uuid.UUID
) -> list[RenderedFigure]:
    """Every card the session has rendered, in index order.

    Read off the `figures/<index>-<slug>/meta.json` files, so the list is
    what the report writer can embed: a dir without a usable meta.json (a
    render that died mid-way) is skipped rather than reported.
    """
    figures_dir = session_dir(project, session_id) / "figures"
    if not figures_dir.is_dir():
        return []
    found: list[tuple[int, RenderedFigure]] = []
    for child in figures_dir.iterdir():
        match = INDEX_DIR_RE.match(child.name)
        if not child.is_dir() or match is None:
            continue
        try:
            meta = json.loads((child / "meta.json").read_text())
        except (OSError, json.JSONDecodeError):
            continue
        plot_id = str(meta.get("plot_id", child.name.split("-", 1)[1]))
        found.append(
            (int(match.group(1)), _rendered_from_meta(child.name, meta, plot_id))
        )
    return [figure for _index, figure in sorted(found, key=lambda pair: pair[0])]


__all__ = [
    "CARD_IDS",
    "PAIR_CARDS",
    "RENDER_TIMEOUT_S",
    "SET_CARDS",
    "FigureSource",
    "PlotError",
    "RenderedFigure",
    "cards_index",
    "list_rendered_figures",
    "render_figure",
]
