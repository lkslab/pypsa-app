"""Baseline runs: finding or dispatching a project's reference run per model.

A baseline run executes a model's reference config, read from the knowledge
base's recipe, through the normal runs pipeline. Local backend only in this
phase: an HPC submission would run a bundle-authored overlay in a workdir
snakedispatch never prepared for that model's own toolchain.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sqlalchemy import select

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import Run, RunStatus
from pypsa_app.backend.services.agent.baseline_profile import (
    effective_config,
    load_profile,
    read_variant,
    render_templates,
    solved_network_path,
)
from pypsa_app.backend.services.projects.workdir import (
    baseline_config_relpath,
    has_workflow_clone,
    project_dir,
    read_baseline_config,
    resolve_workdir_file,
    write_baseline_config,
)
from pypsa_app.backend.services.runs.backend_registry import LOCAL_BACKEND_URL
from pypsa_app.backend.services.runs.dispatch import RunCreateParams, dispatch_run
from pypsa_app.backend.services.runs.status import TERMINAL_STATUSES
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.validation import InvalidPathError

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import (
        AgentSession,
        Project,
        SnakedispatchBackend,
        User,
    )
    from pypsa_app.backend.referee.bundle import ModelName


class BaselineError(DomainError):
    """A baseline could not be ensured. Client-facing."""

    status_code = 422


class BaselineOverlayMissingError(DomainError):
    """A baseline run's overlay config no longer exists in the workdir."""

    status_code = 409


@dataclass(frozen=True)
class BaselineState:
    """One baseline run's status and where its solved network lands."""

    run_id: uuid.UUID
    status: RunStatus
    variant: str
    solved_path: str
    ready: bool


def _solved_exists(project: Project, solved_path: str) -> bool:
    """Whether the solved network the profile names has actually been written."""
    try:
        resolve_workdir_file(project, solved_path)
    except InvalidPathError:
        return False
    return True


def baseline_state(project: Project, run: Run, *, model: ModelName) -> BaselineState:
    """One baseline run's state, its solved path rendered from its own overlay.

    Reads the overlay back from the workdir rather than trusting a caller's
    copy, so the state always reflects what the run actually shipped with.
    """
    configfile = run.configfile
    if configfile is None:
        msg = f"baseline run {run.id} has no configfile"
        raise BaselineError(msg)
    variant = configfile.rsplit("/", 1)[-1]
    profile = load_profile(settings.knowledge_path, model)
    try:
        overlay_text = read_baseline_config(project, variant)
    except FileNotFoundError as exc:
        msg = "Baseline overlay is missing from the workdir"
        raise BaselineOverlayMissingError(msg) from exc
    cfg = effective_config(project_dir(project), overlay_text)
    solved_path = solved_network_path(profile, cfg)
    ready = run.status == RunStatus.COMPLETED and _solved_exists(project, solved_path)
    return BaselineState(
        run_id=run.id,
        status=run.status,
        variant=variant,
        solved_path=solved_path,
        ready=ready,
    )


def find_baseline(db: Session, project: Project, variant: str) -> Run | None:
    """The project's most recent non-dead baseline run for ``variant``.

    A run that already failed, crashed or was cancelled does not count, so a
    later `ensure_baseline` starts a fresh one instead of returning a dead run.
    """
    dead = TERMINAL_STATUSES - {RunStatus.COMPLETED}
    return db.scalars(
        select(Run)
        .where(
            Run.project_id == project.id,
            Run.kind == "baseline",
            Run.configfile == baseline_config_relpath(variant),
            Run.status.notin_(dead),
        )
        .order_by(Run.created_at.desc())
    ).first()


def ready_baseline(
    db: Session, project: Project, *, model: ModelName, variant: str | None = None
) -> Run | None:
    """The newest completed baseline whose solved network exists.

    Any variant when ``variant`` is None, otherwise scoped to the one given.
    """
    query = select(Run).where(
        Run.project_id == project.id,
        Run.kind == "baseline",
        Run.status == RunStatus.COMPLETED,
    )
    if variant is not None:
        query = query.where(Run.configfile == baseline_config_relpath(variant))
    query = query.order_by(Run.created_at.desc())
    for run in db.scalars(query):
        if baseline_state(project, run, model=model).ready:
            return run
    return None


async def ensure_baseline(
    db: Session,
    *,
    user: User,
    session: AgentSession,
    project: Project,
    backend: SnakedispatchBackend,
    model: ModelName,
    variant: str,
) -> tuple[Run, bool]:
    """Find the project's baseline run for ``model``/``variant``, or dispatch one.

    Mirrors `create_agent_run`'s workflow handling: a registered project runs
    in place, a provisioned one runs its pinned workflow.
    """
    if backend.url != LOCAL_BACKEND_URL:
        msg = "Baseline runs execute on the local backend only in this phase"
        raise BaselineError(msg)

    existing = find_baseline(db, project, variant)
    if existing is not None:
        return existing, False

    profile = load_profile(settings.knowledge_path, model)
    overlay_text = read_variant(settings.knowledge_path, model, variant)
    relpath = write_baseline_config(project, variant, overlay_text)
    cfg = effective_config(project_dir(project), overlay_text)
    targets = render_templates(profile.targets, cfg)

    if project.path is not None:
        if not has_workflow_clone(project):
            msg = "registered project directory is unavailable"
            raise BaselineError(msg)
        workflow = project.path
    elif project.workflow_url:
        workflow = project.workflow_url
    else:
        msg = "Project has no workflow pinned; call create_workspace first"
        raise BaselineError(msg)

    params = RunCreateParams(
        workflow=workflow,
        configfile=relpath,
        snakemake_args=targets,
        agent_session_id=session.id,
        kind="baseline",
    )
    run = await dispatch_run(
        db, user=user, project=project, backend=backend, params=params
    )
    return run, True


__all__ = [
    "BaselineError",
    "BaselineOverlayMissingError",
    "BaselineState",
    "baseline_state",
    "ensure_baseline",
    "find_baseline",
    "ready_baseline",
]
