"""The turn's input, assembled from its assistant message row alone.

``build_turn_input`` is what the worker calls once it claims a turn: the
prompt, history, monitors, resolved model roles (with their API key), exec,
project and knowledge blocks, backends and title plan. ``wire_request`` is the
transitional glue that adds a minted token and the app URL for the HTTP
hand-over to the agent service.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from pydantic import TypeAdapter

from agent_contract.schemas import AppConfig, TurnRequest
from pypsa_app.backend.auth.credentials import mint_scoped_credential
from pypsa_app.backend.kernel.workdir import live_run, project_dir
from pypsa_app.backend.models import AgentMessage, AgentSession, Project, User
from pypsa_app.backend.schemas.turn import (
    BackendInfo,
    HistoryEntry,
    KnowledgeConfig,
    ModelConfig,
    MonitorContext,
    ProjectDirInfo,
    TitlePlan,
)
from pypsa_app.backend.services.agent.errors import AgentServiceError
from pypsa_app.backend.services.agent.history import build_history
from pypsa_app.backend.services.agent.llm import (
    allowed_models,
    decision_model,
    resolve_connection,
)
from pypsa_app.backend.services.agent.monitors import monitor_context
from pypsa_app.backend.services.agent.retitle import title_plan
from pypsa_app.backend.services.agent.stage import session_stage
from pypsa_app.backend.services.agent.versions import prompt_text
from pypsa_app.backend.services.networks.store import (
    optional_network,
    scan_project_networks,
)
from pypsa_app.backend.services.projects.workflow import default_workflow_url
from pypsa_app.backend.services.runs.access import default_backend, get_user_backends
from pypsa_app.backend.settings import LOCAL_APP_URL_ENV, settings
from pypsa_app.backend.workflows.profile import resolve_workflow
from runner.percall.models import ExecConfig

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session


def resolve_app_url() -> str:
    """The URL the agent service uses to reach this app's API, fixed at boot.

    Server mode uses ``agent_app_url``, which boot validation guarantees is set
    whenever ``agent_service_url`` is. Local mode uses the env var the CLI pins
    before serving. A process started some other way has none, so a turn
    refuses instead of guessing at the frontend's dev-server port.
    """
    app_url = settings.resolved_agent_app_url
    if not app_url:
        msg = (
            "No URL for the agent to reach this app on: start through the "
            "pypsa-app CLI (local mode) or set AGENT_APP_URL (server mode)"
        )
        raise AgentServiceError(503, msg)
    return app_url


@dataclass(frozen=True)
class TurnInput:
    """Everything a turn runs on, assembled from its message row alone.

    Carries no token and no app URL: the worker runs the turn in process with
    the turn's own ``Access``, and ``wire_request`` adds the two for the
    transitional HTTP hand-over.
    """

    session_id: uuid.UUID
    message_id: uuid.UUID
    user_id: uuid.UUID
    project_id: uuid.UUID
    prompt: str
    history: list[HistoryEntry]
    instructions: str | None
    skills: tuple[str, ...]
    invoked_skills: tuple[str, ...]
    monitors: MonitorContext
    roles: dict[str, ModelConfig]
    exec: ExecConfig | None
    project: ProjectDirInfo
    knowledge: KnowledgeConfig | None
    backends: list[BackendInfo]
    local_mode: bool
    timeout: float
    title: TitlePlan | None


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

    Both ride the instance-wide connection. Roles left out fall back to chat
    inside the agent package.
    """
    chat = _model_block(model, db)
    roles = {"chat": {**chat, "kind": "chat"}}
    decision = decision_model(db)
    if decision:
        roles["decision"] = {**chat, "model": decision, "kind": "decision"}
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

    Reads the prompt row, the history before it, the armed monitors, the
    resolved model roles, exec config, project block, knowledge root, the
    user's backends and the title plan. Claims any settled monitor the prompt
    does not carry yet, stamped with the prompt's id, so the caller commits.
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
    return TurnInput(
        session_id=session.id,
        message_id=message.id,
        user_id=session.user_id,
        project_id=session.project_id,
        prompt=prompt_text(prompt_row) if prompt_row is not None else "",
        history=_HISTORY.validate_python(build_history(session)),
        instructions=session.instructions,
        skills=tuple(session.skills),
        invoked_skills=tuple(session.invoked_skills),
        monitors=MonitorContext.model_validate(
            monitor_context(db, session, delivered_message_id=message.prompt_id)
        ),
        roles={
            name: ModelConfig.model_validate(config)
            for name, config in _roles_block(session.model, db).items()
        },
        exec=ExecConfig.model_validate(exec_config) if exec_config else None,
        project=ProjectDirInfo.model_validate(
            {
                "project_id": str(session.project_id),
                "workflow_url": workflow_url,
                "workflow_model": (workflow.model_id if workflow_url else None),
                "profiled": workflow_url is not None and profile is not None,
                "workdir": str(project_dir(project)) if project is not None else "",
                "networks": project_networks_payload(project) if project else [],
                "live_run_id": live_run_id(db, session.project_id),
                "stage": session_stage(db, session),
            }
        ),
        knowledge=KnowledgeConfig(
            root=str(settings.knowledge_path), model=knowledge_model
        ),
        backends=[
            BackendInfo.model_validate(b) for b in backends_payload(db, session.user_id)
        ],
        local_mode=settings.backends_editable,
        timeout=float(settings.agent_turn_timeout),
        title=title_plan(db, session),
    )


def wire_request(db: Session, message_id: uuid.UUID) -> TurnRequest:
    """The input of ``message_id``'s turn plus a minted token and the app URL.

    The glue the HTTP hand-over uses until the worker runs turns in process.
    """
    message = db.get(AgentMessage, message_id)
    if message is None:
        msg = "Turn not found"
        raise AgentServiceError(404, msg)
    turn = build_turn_input(db, message)
    return TurnRequest(
        session_id=str(turn.session_id),
        message_id=str(turn.message_id),
        user_id=str(turn.user_id),
        prompt=turn.prompt,
        history=turn.history,
        instructions=turn.instructions,
        skills=list(turn.skills),
        invoked_skills=list(turn.invoked_skills),
        monitors=turn.monitors,
        roles=turn.roles,
        app=AppConfig(
            base_url=resolve_app_url(),
            turn_token=mint_scoped_credential(
                turn.user_id, turn.project_id, turn.message_id, kind="turn"
            ),
        ),
        exec=turn.exec,
        project=turn.project,
        knowledge=turn.knowledge,
        backends=turn.backends,
        local_mode=turn.local_mode,
        timeout=turn.timeout,
        title=turn.title,
    )


__all__ = [
    "LOCAL_APP_URL_ENV",
    "TurnInput",
    "TurnRequest",
    "backends_payload",
    "build_turn_input",
    "exec_payload",
    "live_run_id",
    "project_networks_payload",
    "resolve_app_url",
    "wire_request",
]
