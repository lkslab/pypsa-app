"""The frozen turn-opening spec and the enrichment that fills it into a wire request.

``TurnSpec`` is what a turn's opener (``turn_open.py``'s ``open_spec`` and its
three thin callers) can build from a session alone, with no I/O beyond the
one DB transaction that inserts the prompt/assistant row pair. ``build_turn_request``
adds what the spec still lacks -- the resolved model and API key, a freshly
minted turn token, the app's own base URL, the exec and knowledge blocks --
and returns the typed ``agent_contract.schemas.TurnRequest`` the agent service's wire
contract defines. This module is a leaf. It must not import ``monitors``,
``history``, ``runs.dispatch``, or anything reaching ``pypsa_app.backend.tasks``,
since ``tasks/flows.py`` imports ``exec_payload`` and ``project_networks_payload``
from here directly, and a lazy-import workaround for that edge is exactly what
the module split removes.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agent_contract.schemas import TurnRequest
from pypsa_app.backend.auth.credentials import mint_scoped_credential
from pypsa_app.backend.kernel.workdir import live_run
from pypsa_app.backend.models import AgentSession, Project, User
from pypsa_app.backend.services.agent.errors import AgentServiceError
from pypsa_app.backend.services.agent.llm import (
    allowed_models,
    decision_model,
    resolve_connection,
)
from pypsa_app.backend.services.agent.retitle import title_plan
from pypsa_app.backend.services.networks.store import (
    optional_network,
    scan_project_networks,
)
from pypsa_app.backend.services.projects.workflow import default_workflow_url
from pypsa_app.backend.services.runs.access import default_backend, get_user_backends
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workflows.profile import resolve_workflow

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.projects.workflow import WorkflowStatusInfo

# Set by the CLI (`cli.py`) before `uvicorn.run`, never through Settings. It
# names the address uvicorn actually bound to, resolved once at boot rather
# than per request.
LOCAL_APP_URL_ENV = "PYPSA_APP_LOCAL_APP_URL"


def resolve_app_url() -> str:
    """The URL the agent service uses to reach this app's API, fixed at boot.

    Server mode returns ``settings.agent_app_url``, which boot validation
    guarantees is set whenever ``agent_service_url`` is (`validate_mode_matrix`).
    Local mode reads the env var the CLI pins before serving. A process
    started some other way (bypassing the CLI) has none, so a turn refuses
    instead of guessing at the frontend's dev-server port.
    """
    if settings.is_local:
        app_url = os.environ.get(LOCAL_APP_URL_ENV)
        if not app_url:
            msg = (
                f"{LOCAL_APP_URL_ENV} is not set. Start the app through the "
                "pypsa-app CLI so it can pin its own URL."
            )
            raise AgentServiceError(503, msg)
        return app_url
    if settings.agent_app_url is None:
        # Unreachable in a boot-validated server. validate_mode_matrix refuses
        # to construct Settings with the assistant enabled and no app URL.
        msg = "AGENT_APP_URL is not configured"
        raise AgentServiceError(503, msg)
    return settings.agent_app_url


@dataclass(frozen=True)
class TurnSpec:
    """Everything a turn's opener knows before enrichment fills in the rest.

    Built once, from a session alone, by ``turn_open.py``'s ``open_spec``.
    ``monitors`` is always the ``monitor_context`` shape. Carries no secrets and no
    tokens. ``build_turn_request`` mints those itself from ``user_id``/``message_id``.
    """

    session_id: uuid.UUID
    message_id: uuid.UUID
    user_id: uuid.UUID
    prompt: str
    history: list[dict[str, Any]]
    project_id: uuid.UUID
    workflow_url: str | None
    workdir: Path
    model: str | None
    instructions: str | None
    # The session's recorded skills (`AgentSession.skills`) as the turn opened.
    skills: tuple[str, ...]
    # The landing tile the chat was opened from, fixed for the session's life.
    study_type: str | None
    monitors: dict[str, Any]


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
    """The turn payload's `exec` block, absent when exec is disabled instance-wide.

    Shared with the figure-regeneration flow, which needs the same block to
    hand the agent service's `/figures/run` route.
    """
    if not settings.agent_exec_active:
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

    Shared with the figure-regeneration flow and the report cell runs, which
    need the same list for a script's read-only record mounts. A converting or
    failed source has no record yet and is left out.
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


def _project_block(
    db: Session, spec: TurnSpec, workflow: WorkflowStatusInfo | None
) -> dict[str, Any]:
    """The request's project block: where the project and its workflow clone
    stand, the study's stage, and the landing state Bob reads (the project's
    networks and the session's specs.yaml).

    The stage and landing modules reach the bundle and run-dispatch services,
    which reach ``tasks``, so they are imported here rather than at module
    scope, keeping this module the leaf ``tasks/flows.py`` imports.
    """
    from pypsa_app.backend.services.agent.landing import (  # noqa: PLC0415
        landing_state,
    )
    from pypsa_app.backend.services.agent.stage import (  # noqa: PLC0415
        study_stage,
    )

    project = db.get(Project, spec.project_id)
    # Read at request time, so the resume turn after a handover lists the
    # networks the handover just promoted.
    landing = (
        landing_state(db, project, spec.session_id) if project is not None else None
    )
    return {
        "project_id": str(spec.project_id),
        "workflow_url": spec.workflow_url,
        "workdir": str(spec.workdir),
        "stage": (
            study_stage(db, project, spec.session_id)
            if project is not None
            else "scoping"
        ),
        "workflow_status": workflow.status if workflow else "absent",
        "workflow_error": workflow.error if workflow else None,
        "networks": landing.networks if landing else [],
        "specs": landing.specs if landing else None,
        "live_run_id": live_run_id(db, spec.project_id),
    }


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


def build_turn_request(
    db: Session, spec: TurnSpec, *, workflow: WorkflowStatusInfo | None = None
) -> TurnRequest:
    """Enrich ``spec`` into the full wire request the agent service takes.

    Adds the resolved model block (with its API key), a turn token minted for
    ``spec.user_id``/``spec.message_id``, this app's own base URL, the exec
    config, the project block (``_project_block``: the clone's status as
    ``workflow`` reports it, the study stage, the landing networks and
    specs), the user's backends, and the knowledge root -- every field a
    ``TurnSpec`` itself has no business carrying. ``workflow`` is read by
    the async caller, since a clone still landing is known only to Prefect's
    client; None reads as absent.
    """
    session = db.get(AgentSession, spec.session_id)
    if session is None:
        msg = "Session not found"
        raise AgentServiceError(404, msg)
    resolved = resolve_workflow(spec.workflow_url or default_workflow_url())
    profile = resolved.profile
    knowledge_model = profile.knowledge_model if profile is not None else None
    return TurnRequest(
        session_id=str(spec.session_id),
        message_id=str(spec.message_id),
        user_id=str(spec.user_id),
        prompt=spec.prompt,
        history=spec.history,
        instructions=spec.instructions,
        skills=list(spec.skills),
        study_type=spec.study_type,
        monitors=spec.monitors,
        roles=_roles_block(spec.model, db),
        app={
            "base_url": resolve_app_url(),
            "turn_token": mint_scoped_credential(
                spec.user_id, spec.project_id, spec.message_id, kind="turn"
            ),
        },
        exec=exec_payload(),
        project=_project_block(db, spec, workflow)
        | {
            "workflow_model": (resolved.model_id if spec.workflow_url else None),
            "profiled": spec.workflow_url is not None and profile is not None,
        },
        knowledge={"root": str(settings.knowledge_path), "model": knowledge_model},
        backends=backends_payload(db, spec.user_id),
        local_mode=settings.is_local,
        timeout=float(settings.agent_turn_timeout),
        title=title_plan(db, session),
    )


__all__ = [
    "LOCAL_APP_URL_ENV",
    "TurnRequest",
    "TurnSpec",
    "backends_payload",
    "build_turn_request",
    "exec_payload",
    "live_run_id",
    "project_networks_payload",
    "resolve_app_url",
]
