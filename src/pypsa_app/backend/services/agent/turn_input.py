"""The turn's input, assembled from its assistant message row alone.

``build_turn_input`` is what the worker calls once it claims a turn.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter

from pypsa_app.backend.kernel.workdir import has_workflow, live_run, project_dir
from pypsa_app.backend.models import AgentMessage, AgentSession, Project, User
from pypsa_app.backend.schemas.agent import AgentMessageParts, MessagePart
from pypsa_app.backend.schemas.turn import (
    BackendInfo,
    HistoryEntry,
    KnowledgeConfig,
    ModelConfig,
    MonitorContext,
    ProjectDirInfo,
    StudyInputs,
    TitlePlan,
)
from pypsa_app.backend.services.agent.errors import AgentServiceError
from pypsa_app.backend.services.agent.figures.log import session_history
from pypsa_app.backend.services.agent.history import build_history
from pypsa_app.backend.services.agent.llm import (
    allowed_models,
    decision_model,
    resolve_connection,
    resolve_decision_connection,
)
from pypsa_app.backend.services.agent.monitors import monitor_context
from pypsa_app.backend.services.agent.planned_run import (
    project_comparisons,
    study_inputs,
)
from pypsa_app.backend.services.agent.retitle import title_plan
from pypsa_app.backend.services.agent.versions import prompt_text
from pypsa_app.backend.services.networks.store import (
    optional_network,
    run_networks,
    scan_project_networks,
)
from pypsa_app.backend.services.projects.workflow import (
    _from_task_status,
    default_workflow_url,
)
from pypsa_app.backend.services.runs.access import default_backend, get_user_backends
from pypsa_app.backend.services.tasks.queue import latest_task, task_status
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workflows.profile import resolve_workflow
from runner.percall.models import ExecConfig

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.turn import Stage

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class TurnInput:
    """Everything a turn runs on, assembled from its message row alone.

    Carries no token and no app URL: the worker runs the turn in process with
    the turn's own ``Access``.
    """

    session_id: uuid.UUID
    message_id: uuid.UUID
    user_id: uuid.UUID
    project_id: uuid.UUID
    prompt: str
    history: list[HistoryEntry]
    instructions: str | None
    # The session's recorded skills (`AgentSession.skills`) as the turn opened.
    skills: tuple[str, ...]
    monitors: MonitorContext
    roles: dict[str, ModelConfig]
    exec: ExecConfig | None
    project: ProjectDirInfo
    knowledge: KnowledgeConfig | None
    backends: list[BackendInfo]
    local_mode: bool
    timeout: float
    title: TitlePlan | None
    # The parts already on the row (resume and skill chips), seeding the sink.
    parts: tuple[MessagePart, ...]
    # The project holds a solved network, or the session is a study whose
    # input plots the store can draw: the figure ranker runs this turn
    # (lkslab/pypsa-app#495, #496).
    figures_possible: bool = False
    # "countries" when the study's settled countries differ from those its
    # last decision over input plots framed, "scope" when the study left
    # scoping since its last decision: the ranker's events over them.
    figures_trigger: str | None = None
    figures_countries: tuple[str, ...] = ()
    # An event turn's finished runs (the prompt row's run-ref parts) and the
    # networks those runs produced, the ranker's event mode.
    event_run_ids: tuple[str, ...] = ()
    event_networks: tuple[str, ...] = ()


def _model_block(model: str | None, db: Session) -> dict[str, Any]:
    """Model and provider fields, from the instance-wide assistant connection."""
    connection = resolve_connection(db)
    allowed = allowed_models(db)
    if connection is None or not allowed:
        raise AgentServiceError(
            503, "No assistant model is configured. Ask an admin to enable one."
        )
    # A stale session choice degrades to the default rather than erroring.
    resolved_model = model if model in allowed else allowed[0]
    return {
        "model": resolved_model,
        "api_key": connection.api_key,
        "base_url": connection.base_url,
    }


def _roles_block(model: str | None, db: Session) -> dict[str, dict[str, Any]]:
    """The turn's role map: `chat`, plus `decision` when one is assigned.

    Chat rides the instance-wide chat connection, the decision role its own
    (`resolve_decision_connection`: chat's until a decision key or base URL
    is set). Roles left out fall back to chat inside the agent package.
    """
    chat = _model_block(model, db)
    roles = {"chat": {**chat, "kind": "chat"}}
    decision = decision_model(db)
    connection = resolve_decision_connection(db) if decision else None
    if decision and connection is not None:
        roles["decision"] = {
            "model": decision,
            "api_key": connection.api_key,
            "base_url": connection.base_url,
            "kind": "decision",
        }
    return roles


def exec_payload() -> dict[str, Any] | None:
    """The turn payload's `exec` block, absent when exec is disabled instance-wide."""
    if not settings.exec_active:
        return None
    return {
        "python": settings.agent_exec_python,
        "timeout": settings.agent_exec_timeout,
        "output_cap": settings.agent_exec_output_cap,
        "default_repo_url": default_workflow_url(),
        "dryrun_timeout": settings.agent_dryrun_timeout,
        "report_run_timeout": settings.report_run_timeout,
        "pixi_path": settings.pixi_path,
    }


def project_networks_payload(project: Project) -> list[dict[str, str]]:
    """A project's ready networks keyed by record path, as the agent-facing list.

    Shared with the report cell runs, which need the same list for a script's
    read-only record mounts. A converting or failed source has no record yet
    and is left out.
    """
    payload: list[dict[str, str]] = []
    for entry in scan_project_networks(project, live=True).entries:
        if entry.state != "ready":
            continue
        # A record deleted since the scan drops its entry, not the payload.
        record = optional_network(project, entry.path)
        if record is not None:
            payload.append(
                {"path": entry.path, "name": entry.name, "record_path": str(record)}
            )
    return payload


def workflow_state(db: Session, project: Project) -> tuple[str, str | None]:
    """The project's workflow clone status and failure reason, as the sync twin
    of ``projects.workflow.workflow_status`` reports them (no branch read).

    Best effort: a failed read leaves the turn reading `absent` rather than
    failing it.
    """
    if has_workflow(project):
        return "ready", None
    try:
        task = latest_task(db, kind="clone", project_id=project.id)
        if task is None:
            return "absent", None
        status = _from_task_status(project, task_status(task))
    except Exception:
        logger.warning(
            "Could not read the workflow status for a turn",
            exc_info=True,
            extra={"project_id": str(project.id)},
        )
        return "absent", None
    return status.status, status.error


def _project_block(
    db: Session, session: AgentSession, project: Project | None
) -> dict[str, Any]:
    """The input's project block: where the project and its workflow clone
    stand, the study's stage, and the landing state Bob reads (the project's
    networks and the session's specs.yaml).

    The landing module reaches the artifact services, so it is imported here
    rather than at module scope.
    """
    from pypsa_app.backend.services.agent.landing import (  # noqa: PLC0415
        landing_state,
    )
    from pypsa_app.backend.services.agent.stage import (  # noqa: PLC0415
        study_stage,
    )

    if project is None:
        return {
            "project_id": str(session.project_id),
            "workdir": "",
            "stage": "scoping",
            "live_run_id": None,
        }
    # Read at turn start, so the resume turn after a handover lists the
    # networks the handover just promoted.
    landing = landing_state(db, project, session.id)
    status, error = workflow_state(db, project)
    return {
        "project_id": str(session.project_id),
        "workflow_url": project.workflow_url,
        "workdir": str(project_dir(project)),
        "stage": study_stage(db, project, session.id),
        "workflow_status": status,
        "workflow_error": error,
        "networks": landing.networks,
        "specs": landing.specs,
        "inputs": _study_inputs(db, project, session),
        "comparisons": _comparisons(db, project),
        "live_run_id": live_run_id(db, session.project_id),
    }


def _study_inputs(
    db: Session, project: Project, session: AgentSession
) -> dict[str, Any] | None:
    """The study's input plots for the landing, None outside a study or when
    they cannot be read (a turn never fails on them)."""
    try:
        inputs = study_inputs(db, project, session.id)
    except Exception:
        logger.warning("input plots unreadable for the landing", exc_info=True)
        return None
    return inputs.model_dump() if inputs is not None else None


def _comparisons(db: Session, project: Project) -> list[dict[str, Any]]:
    """The runs whose scenarios compare, for the landing; none when they
    cannot be read (a turn never fails on them)."""
    try:
        found = project_comparisons(db, project)
    except Exception:
        logger.warning("comparisons unreadable for the landing", exc_info=True)
        return []
    return [c.model_dump() for c in found]


def live_run_id(db: Session, project_id: uuid.UUID) -> str | None:
    """The id of the run live on the project, or None when idle.

    Its presence makes the agent mount the workdir read-only for the call.
    """
    project = db.get(Project, project_id)
    run = live_run(db, project) if project is not None else None
    return str(run.id) if run is not None else None


def backends_payload(db: Session, user_id: uuid.UUID) -> list[dict[str, Any]]:
    """The backends the user may run on, the one a nameless run picks flagged."""
    user = db.get(User, user_id)
    if user is None:
        return []
    available = get_user_backends(user, db)
    fallback = default_backend(available)
    return [
        {"name": b.name, "type": str(b.type), "default": b is fallback}
        for b in available
    ]


_HISTORY = TypeAdapter(list[HistoryEntry])


def build_turn_input(db: Session, message: AgentMessage) -> TurnInput:
    """Assemble the input of the turn ``message`` (its assistant row) opens.

    Claims any settled monitor the prompt does not carry yet, so the caller commits.
    """
    session = db.get(AgentSession, message.session_id)
    if session is None:
        msg = "Session not found"
        raise AgentServiceError(404, msg)
    project = db.get(Project, session.project_id)
    prompt_row = db.get(AgentMessage, message.prompt_id) if message.prompt_id else None
    workflow_url = project.workflow_url if project is not None else None
    workflow = resolve_workflow(workflow_url or default_workflow_url())
    profile = workflow.profile
    knowledge_model = profile.knowledge_model if profile is not None else None
    exec_config = exec_payload()
    project_info = ProjectDirInfo.model_validate(
        _project_block(db, session, project)
        | {
            "workflow_model": (workflow.model_id if workflow_url else None),
            "profiled": workflow_url is not None and profile is not None,
        }
    )
    event_run_ids = _event_run_ids(prompt_row)
    inputs_possible, trigger, countries = _input_figures(
        db, session, project_info.inputs, project_info.stage
    )
    return TurnInput(
        session_id=session.id,
        message_id=message.id,
        user_id=session.user_id,
        project_id=session.project_id,
        prompt=prompt_text(prompt_row) if prompt_row is not None else "",
        history=_HISTORY.validate_python(build_history(session)),
        instructions=session.instructions,
        skills=tuple(session.skills),
        monitors=MonitorContext.model_validate(
            monitor_context(db, session, delivered_message_id=message.prompt_id)
        ),
        roles={
            name: ModelConfig.model_validate(config)
            for name, config in _roles_block(session.model, db).items()
        },
        exec=ExecConfig.model_validate(exec_config) if exec_config else None,
        project=project_info,
        knowledge=KnowledgeConfig(
            root=str(settings.knowledge_path), model=knowledge_model
        ),
        backends=[
            BackendInfo.model_validate(b) for b in backends_payload(db, session.user_id)
        ],
        local_mode=settings.backends_editable,
        timeout=float(settings.agent_turn_timeout),
        title=title_plan(db, session),
        parts=tuple(AgentMessageParts.model_validate(message.parts or {}).parts),
        figures_possible=inputs_possible
        or any(n.solved for n in project_info.networks),
        figures_trigger=trigger,
        figures_countries=countries,
        event_run_ids=event_run_ids,
        event_networks=_event_networks(project, event_run_ids),
    )


def _input_figures(
    db: Session, session: AgentSession, inputs: StudyInputs | None, stage: Stage
) -> tuple[bool, str | None, tuple[str, ...]]:
    """Whether the study's input plots are drawable, and the trigger of an
    event over them: `countries` when the planned run's settled countries
    moved since the last decision that framed them, else `scope` when the
    last decision saw the study still scoping and it no longer is."""
    if inputs is None or not inputs.plots:
        return False, None, ()
    countries = tuple(inputs.countries or ())
    if not countries or inputs.scope_kind != "planned":
        return True, None, countries
    history = session_history(db, session.id)
    if history.last_window != countries:
        return True, "countries", countries
    if history.last_stage == "scoping" and stage != "scoping":
        return True, "scope", countries
    return True, None, countries


def _event_run_ids(prompt_row: AgentMessage | None) -> tuple[str, ...]:
    """The runs an event prompt row names through its run-ref parts."""
    if prompt_row is None or prompt_row.role != "event":
        return ()
    parts = (prompt_row.parts or {}).get("parts", [])
    return tuple(
        str(part["run_id"])
        for part in parts
        if isinstance(part, dict)
        and part.get("type") == "run-ref"
        and part.get("run_id")
    )


def _event_networks(
    project: Project | None, run_ids: tuple[str, ...]
) -> tuple[str, ...]:
    """The ready networks the event's runs produced, by record path."""
    if project is None or not run_ids:
        return ()
    paths: list[str] = []
    for run_id in run_ids:
        try:
            paths += [e.path for e in run_networks(project, uuid.UUID(run_id))]
        except ValueError:
            continue
    return tuple(dict.fromkeys(paths))


__all__ = [
    "TurnInput",
    "backends_payload",
    "build_turn_input",
    "exec_payload",
    "live_run_id",
    "project_networks_payload",
]
