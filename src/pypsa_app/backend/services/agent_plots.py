"""Render a plot card into a session's figures dir.

A card is a deterministic subprocess (`pypsa_app.plots.cards.<plot_id>`, the
CLI contract in `plots/lib.py`): this module resolves the network and
optional reference the card reads from a caller-supplied `FigureSource`,
shells the card out, and turns its `meta.json` into a `RenderedFigure` the
back-channel routes hand back to the agent.
"""

from __future__ import annotations

import importlib.resources
import json
import os
import shutil
import subprocess
import sys
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel
from sqlalchemy import select

from pypsa_app.backend.models import Run
from pypsa_app.backend.referee.bundle import (
    ModelName,  # noqa: TC001 (a pydantic field type, resolved at runtime)
)
from pypsa_app.backend.services.agent_baseline import (
    BaselineError,
    baseline_state,
    ready_baseline,
)
from pypsa_app.backend.services.agent_figures import next_figure_index
from pypsa_app.backend.services.baseline_profile import ProfileError
from pypsa_app.backend.services.project_workdir import (
    baseline_config_relpath,
    ensure_session_dir,
    project_dir,
    resolve_workdir_file,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.validation import InvalidPathError

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

RENDER_TIMEOUT_S = 300


class PlotError(Exception):
    """A card could not be rendered. Client-facing, never carries a host path."""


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


class FigureSource(BaseModel):
    """What network a card renders, resolved to a workdir path before the shell-out."""

    kind: Literal["baseline", "network"]
    model: ModelName = "pypsa-eur"
    variant: str = "config.yaml"
    # workdir-relative, kind == "network" only
    path: str | None = None
    # kind == "network" only: the run that produced this network, passed
    # through verbatim so the post-oracle's run_prefix match can find it
    run_id: str | None = None


class RenderedFigure(BaseModel):
    """One card render's result, ready to hand back to the agent."""

    figure_id: str
    interactive_id: str
    name: str
    caption: str
    media_type: str = "image/png"
    plot_id: str
    params: dict[str, Any]
    numbers: dict[str, Any]
    source: dict[str, Any]


def _resolve_baseline_run(db: Session, project: Project, source: FigureSource) -> Run:
    """The project's ready baseline run for `source`, or a `PlotError` naming
    the newest matching run's actual status when none is ready."""
    run = ready_baseline(db, project, model=source.model, variant=source.variant)
    if run is not None:
        return run
    fallback = db.scalars(
        select(Run)
        .where(
            Run.project_id == project.id,
            Run.kind == "baseline",
            Run.configfile == baseline_config_relpath(source.variant),
        )
        .order_by(Run.created_at.desc())
    ).first()
    status = fallback.status.value if fallback is not None else "none"
    msg = (
        f"baseline {source.variant} is not ready (status {status}), "
        "call ensure_baseline"
    )
    raise PlotError(msg)


def _resolve_source(
    db: Session, project: Project, source: FigureSource
) -> tuple[Path, str, str | None]:
    """The card's network: (absolute path, workdir-relative path, run id)."""
    if source.kind == "baseline":
        try:
            run = _resolve_baseline_run(db, project, source)
            state = baseline_state(project, run, model=source.model)
        except (BaselineError, ProfileError) as exc:
            raise PlotError(str(exc)) from exc
        except FileNotFoundError as exc:
            msg = "baseline overlay is missing from the workdir"
            raise PlotError(msg) from exc
        path = resolve_workdir_file(project, state.solved_path)
        return path, state.solved_path, str(run.id)
    if source.path is None:
        msg = "network source needs a path"
        raise PlotError(msg)
    try:
        path = resolve_workdir_file(project, source.path)
    except InvalidPathError as exc:
        msg = f"network file not found: {source.path}"
        raise PlotError(msg) from exc
    return path, source.path, None


def _resolve_reference(
    db: Session, project: Project, source: FigureSource, reference: str
) -> Path | None:
    """The house comparison network: the project's ready baseline, only for a
    `network` source under `auto`. A `baseline` source has nothing to compare
    itself against, and `none` always disables it."""
    if reference != "auto" or source.kind != "network":
        return None
    try:
        run = ready_baseline(db, project, model=source.model)
    except (BaselineError, ProfileError, FileNotFoundError):
        return None
    if run is None:
        return None
    state = baseline_state(project, run, model=source.model)
    try:
        return resolve_workdir_file(project, state.solved_path)
    except InvalidPathError:
        return None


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


def render_figure(  # noqa: PLR0913 (the render call's full parameter set)
    db: Session,
    project: Project,
    session_id: uuid.UUID,
    *,
    plot_id: str,
    params: dict[str, Any],
    source: FigureSource,
    reference: Literal["auto", "none"] = "auto",
    slug: str | None = None,
) -> RenderedFigure:
    """Shell out to one plot card, storing its triple under the session dir."""
    if plot_id not in CARD_IDS:
        legal = ", ".join(sorted(CARD_IDS))
        msg = f"unknown plot_id '{plot_id}'. Legal cards: {legal}"
        raise PlotError(msg)

    network_path, network_rel, run_id = _resolve_source(db, project, source)
    reference_path = _resolve_reference(db, project, source, reference)
    if source.kind == "baseline":
        source_json: dict[str, Any] = {
            "kind": "baseline",
            "model": source.model,
            "variant": source.variant,
            "path": network_rel,
            "run_id": run_id,
        }
    else:
        source_json = {"kind": "network", "path": network_rel}
        if source.run_id is not None:
            source_json["run_id"] = source.run_id

    dir_name = slug or plot_id
    index, outdir = _claim_figure_dir(project, session_id, dir_name)

    root = project_dir(project)
    cmd = [
        sys.executable,
        "-m",
        f"pypsa_app.plots.cards.{plot_id}",
        "--network",
        str(network_path),
        "--source",
        json.dumps(source_json),
        "--params",
        json.dumps(params),
        "--reference",
        str(reference_path) if reference_path is not None else "none",
        "--outdir",
        str(outdir),
    ]
    basemaps_dir = settings.knowledge_path / "basemaps"
    if basemaps_dir.is_dir():
        cmd += ["--basemaps", str(basemaps_dir)]

    env = os.environ.copy()
    env["MPLBACKEND"] = "Agg"

    try:
        result = subprocess.run(  # noqa: S603 (a fixed module path plus this service's own JSON args, not shell input)
            cmd,
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            timeout=RENDER_TIMEOUT_S,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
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

    return RenderedFigure(
        figure_id=f"{index}-{dir_name}/figure.png",
        interactive_id=f"{index}-{dir_name}/figure.html",
        name=plot_id,
        caption=meta.get("caption", ""),
        plot_id=meta.get("plot_id", plot_id),
        params=meta.get("params", {}),
        numbers=meta.get("numbers", {}),
        source=meta.get("source", {}),
    )


__all__ = [
    "CARD_IDS",
    "RENDER_TIMEOUT_S",
    "FigureSource",
    "PlotError",
    "RenderedFigure",
    "cards_index",
    "render_figure",
]
