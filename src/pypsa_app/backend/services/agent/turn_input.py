"""The turn's input, assembled from its assistant message row alone.

``build_turn_input`` is what the worker calls once it claims a turn.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import TypeAdapter
from sqlalchemy import select

from knowledge import Knowledge, Policy
from pypsa_app.backend.errors import NotFoundError, UnavailableError
from pypsa_app.backend.models import AgentMessage, AgentSession, Project, Report
from pypsa_app.backend.schemas.agent import (
    AgentMessageParts,
    MessageContext,
    MessagePart,
    TabRef,
)
from pypsa_app.backend.schemas.exec import ExecConfig
from pypsa_app.backend.schemas.turn import (
    BackendInfo,
    HistoryEntry,
    ModelConfig,
    MonitorContext,
    ProjectDirInfo,
    TitlePlan,
)
from pypsa_app.backend.services.agent.history import build_history
from pypsa_app.backend.services.agent.resume import monitor_context
from pypsa_app.backend.services.agent.titles import title_plan
from pypsa_app.backend.services.agent.versions import prompt_text
from pypsa_app.backend.services.execution.view import (
    backends_payload,
    exec_payload,
)
from pypsa_app.backend.services.llm import (
    allowed_models,
    resolve_connection,
)
from pypsa_app.backend.services.study.lifecycle import open_study_of
from pypsa_app.backend.services.study.specs import specs_block
from pypsa_app.backend.services.study.stage import session_stage
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.paths import has_workflow, project_dir
from pypsa_app.backend.workflows.profile import resolve_workflow
from pypsa_app.backend.workflows.selection import default_workflow_url

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


@dataclass(frozen=True)
class TurnView:
    """What the user had on screen when sending the prompt."""

    focused_report_id: uuid.UUID | None = None
    line: str | None = None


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
    skills: tuple[str, ...]
    invoked_skills: tuple[str, ...]
    monitors: MonitorContext
    model: ModelConfig
    exec: ExecConfig | None
    project: ProjectDirInfo
    knowledge: Knowledge | None
    policy: Policy | None
    backends: list[BackendInfo]
    local_mode: bool
    timeout: float
    title: TitlePlan | None
    # The parts already on the row (resume and skill chips), seeding the sink.
    parts: tuple[MessagePart, ...]
    view: TurnView


def _model_config(model: str | None, db: Session) -> ModelConfig:
    """The turn's model, from the instance-wide assistant connection."""
    connection = resolve_connection(db)
    allowed = allowed_models(db)
    if connection is None or not allowed:
        msg = "No assistant model is configured. Ask an admin to enable one."
        raise UnavailableError(msg)
    # A stale session choice degrades to the default rather than erroring.
    return ModelConfig(
        model=model if model in allowed else allowed[0],
        api_key=connection.api_key,
        base_url=connection.base_url,
    )


def _report_id(ref: TabRef) -> uuid.UUID | None:
    if ref.kind != "report":
        return None
    return uuid.UUID(ref.id)


def _view(
    db: Session, project_id: uuid.UUID, prompt_row: AgentMessage | None
) -> TurnView:
    """The prompt's stored context as the focused report and the line for the model.

    Report ids resolve against ``project_id`` in one query; an id that is not a
    report of the project is dropped.
    """
    if prompt_row is None or not prompt_row.context:
        return TurnView()
    context = MessageContext.model_validate(prompt_row.context)
    wanted = {
        rid
        for ref in [context.focused, *context.open]
        if ref and (rid := _report_id(ref))
    }
    reports = (
        {
            r.id: r
            for r in db.scalars(
                select(Report).where(
                    Report.project_id == project_id, Report.id.in_(wanted)
                )
            )
        }
        if wanted
        else {}
    )

    def describe(ref: TabRef) -> str | None:
        rid = _report_id(ref)
        if rid is None:
            return f"{ref.kind} {ref.id}"
        report = reports.get(rid)
        return f"report {report.name} ({report.slug})" if report is not None else None

    focused = describe(context.focused) if context.focused is not None else None
    focused_report = (
        _report_id(context.focused) if focused and context.focused is not None else None
    )
    also: list[str] = []
    for ref in context.open:
        text = describe(ref)
        if text is not None and text != focused and text not in also:
            also.append(text)
    if focused is None and not also:
        return TurnView()
    parts = []
    if focused is not None:
        parts.append(f"focused {focused}")
    if also:
        parts.append(f"also open: {', '.join(also)}")
    return TurnView(
        focused_report_id=focused_report,
        line=f"On screen: {'; '.join(parts)}.",
    )


_HISTORY = TypeAdapter(list[HistoryEntry])


def build_turn_input(
    db: Session, message: AgentMessage, networks: list[dict[str, str]]
) -> TurnInput:
    """Assemble the input of the turn ``message`` opens, folding any pending monitor
    wake into its prompt, so the caller commits."""
    session = db.get(AgentSession, message.session_id)
    if session is None:
        msg = "Session not found"
        raise NotFoundError(msg)
    project = db.get(Project, session.project_id)
    assert message.prompt_id is not None, "a queued turn always has a prompt"  # noqa: S101
    prompt_row = db.get(AgentMessage, message.prompt_id)
    # Workflow and profile follow the requested url, like `effective_profile`; only
    # the checkout-facing fields below wait for the landed clone.
    requested_url = project.workflow_url if project is not None else None
    workflow = resolve_workflow(requested_url or default_workflow_url())
    workflow_url = (
        requested_url if project is not None and has_workflow(project) else None
    )
    profile = workflow.profile
    knowledge_model = profile.knowledge_model if profile is not None else None
    exec_config = exec_payload()
    study = open_study_of(db, session.id)
    return TurnInput(
        session_id=session.id,
        message_id=message.id,
        user_id=session.user_id,
        project_id=session.project_id,
        prompt=prompt_text(prompt_row) if prompt_row is not None else "",
        history=_HISTORY.validate_python(build_history(session)),
        skills=tuple(session.skills),
        invoked_skills=tuple(session.invoked_skills),
        monitors=MonitorContext.model_validate(
            monitor_context(db, session, delivered_message_id=message.prompt_id)
        ),
        model=_model_config(session.model, db),
        exec=ExecConfig.model_validate(exec_config) if exec_config else None,
        project=ProjectDirInfo.model_validate(
            {
                "project_id": str(session.project_id),
                "workflow_url": workflow_url,
                "workflow_model": (workflow.model_id if workflow_url else None),
                "profiled": workflow_url is not None and profile is not None,
                "workdir": str(project_dir(project)) if project is not None else "",
                "networks": networks,
                "stage": session_stage(db, session),
                "specs_block": (
                    specs_block(study.specs or {}, profile)
                    if study is not None
                    else None
                ),
            }
        ),
        knowledge=Knowledge.open(settings.knowledge_path, knowledge_model),
        policy=Policy.open(settings.knowledge_path),
        backends=[
            BackendInfo.model_validate(b) for b in backends_payload(db, session.user_id)
        ],
        local_mode=settings.backends_editable,
        timeout=float(settings.agent_turn_timeout),
        title=title_plan(db, session),
        parts=tuple(AgentMessageParts.model_validate(message.parts or {}).parts),
        view=_view(db, session.project_id, prompt_row),
    )


__all__ = ["TurnInput", "TurnView", "build_turn_input"]
