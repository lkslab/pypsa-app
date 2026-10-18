"""What a turn's tools do to the session's project, as services over its ``Access``.

Each function is a body the agent back-channel routes used to hold: the agent
calls them directly with the turn's own ``Access`` and session. Writes open with
the editor requirement. Run, workflow and bundle starts arm the session's monitor
over what they started.
"""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING

from pypsa_app.backend.kernel.workdir import (
    SESSION_RUNS_DIR,
    live_run,
    read_report_file,
    run_label,
)
from pypsa_app.backend.models import MonitorKind, ProjectRole
from pypsa_app.backend.policy import require
from pypsa_app.backend.schemas.agent import (
    AgentBundleSubmitResponse,
    AgentLiveRunResponse,
    AgentReportResponse,
    AgentReportSaved,
    AgentRunCancelResponse,
    AgentRunCreatedResponse,
    AgentRunStatusResponse,
    AgentWorkflowClonedResponse,
    MonitorResponse,
)
from pypsa_app.backend.services.agent.bundle import (
    MANIFEST_NAME,
    read_manifest,
    submit_bundle,
)
from pypsa_app.backend.services.agent.errors import (
    InvalidTurnArgumentError,
    NoSessionReportError,
)
from pypsa_app.backend.services.agent.monitors import (
    arm_by_subject,
    arm_monitor,
    monitor_run_status,
    to_response,
)
from pypsa_app.backend.services.agent.run_view import build_run_view, get_project_run
from pypsa_app.backend.services.agent.session_report import (
    edit_session_report,
    save_session_report,
    session_report,
)
from pypsa_app.backend.services.projects.workflow import clone_project_workflow
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.services.runs.access import get_user_backends, select_backend
from pypsa_app.backend.services.runs.callback import send_pending
from pypsa_app.backend.services.runs.dispatch import (
    RunCreateParams,
    dispatch_run,
    resolve_run_target,
)

if TYPE_CHECKING:
    from datetime import datetime

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, Report
    from pypsa_app.backend.policy import Access
    from pypsa_app.backend.services.runs.backend_registry import BackendRegistry

logger = logging.getLogger(__name__)

CONFIGFILE_MAX = 512
REPORT_TEXT_MAX = 200_000
MONITOR_TIMEOUT_MAX = 7200


def _check_text(name: str, value: str, *, longest: int, shortest: int = 0) -> None:
    if not shortest <= len(value) <= longest:
        msg = f"{name} must be {shortest} to {longest} characters, got {len(value)}"
        raise InvalidTurnArgumentError(msg)


def _report_response(report: Report) -> AgentReportResponse:
    return AgentReportResponse(
        report_id=report.id,
        name=report.name,
        markdown=read_report_file(report.project, report.id),
        updated_at=report.updated_at,
    )


def read_report_action(
    db: Session, access: Access, session: AgentSession
) -> AgentReportResponse:
    """The session's bound report, markdown plus the ``updated_at`` token a save
    must echo back. ``NoSessionReportError`` before the session's first save.
    """
    require(access, ProjectRole.EDITOR)
    report = session_report(db, session)
    if report is None:
        raise NoSessionReportError
    return _report_response(report)


def save_report_action(
    db: Session,
    access: Access,
    session: AgentSession,
    *,
    expected: datetime | None,
    markdown: str,
) -> AgentReportSaved:
    """Save the whole document as the session's own report ("Findings").

    One report per session, created by its first write and updated by every later
    one. Once the session has a report, ``expected`` must match its current
    ``updated_at``: a missing or stale token is a conflict carrying the current report.
    """
    require(access, ProjectRole.EDITOR)
    _check_text("markdown", markdown, longest=REPORT_TEXT_MAX)
    report = save_session_report(
        db, access, session, expected=expected, markdown=markdown
    )
    logger.info(
        "Agent report saved",
        extra={"report_id": str(report.id), "created_by": access.user.username},
    )
    return AgentReportSaved(
        report_id=report.id, name=report.name, updated_at=report.updated_at
    )


def edit_report_action(
    db: Session, access: Access, session: AgentSession, old: str, new: str
) -> AgentReportResponse:
    """Replace one unique snippet of the session's report, no token needed."""
    require(access, ProjectRole.EDITOR)
    _check_text("old_string", old, longest=REPORT_TEXT_MAX)
    _check_text("new_string", new, longest=REPORT_TEXT_MAX)
    report = edit_session_report(db, access, session, old, new)
    logger.info(
        "Agent report edited",
        extra={"report_id": str(report.id), "created_by": access.user.username},
    )
    return _report_response(report)


async def start_session_run(  # noqa: PLR0913 - the run tool's own arguments
    db: Session,
    access: Access,
    session: AgentSession,
    registry: BackendRegistry,
    *,
    configfile: str,
    targets: list[str] | None,
    snakemake_args: list[str] | None,
    pull: list[str] | None,
    backend: str | None,
) -> AgentRunCreatedResponse:
    """Dispatch a run in the session's project workdir, in place for a registered
    project, and arm the session's monitor over it.
    """
    require(access, ProjectRole.EDITOR)
    _check_text("configfile", configfile, shortest=1, longest=CONFIGFILE_MAX)
    # JobCreate has no targets field, so targets ride the tail of snakemake_args,
    # behind a "--" so no preceding nargs flag such as --configfile eats them.
    args = ((snakemake_args or []) + (["--", *targets] if targets else [])) or None
    run_backend, workflow = resolve_run_target(
        db,
        user=access.user,
        project=access.project,
        registry=registry,
        backend_name=backend,
    )
    params = RunCreateParams(
        workflow=workflow,
        configfile=configfile,
        snakemake_args=args,
        pull=pull,
        agent_session_id=session.id,
    )
    run = await dispatch_run(db, access=access, backend=run_backend, params=params)
    monitor = arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=configfile,
        message=f"Started run {run.id} ({configfile}).",
    )
    logger.info(
        "Agent run created",
        extra={"run_id": str(run.id), "created_by": access.user.username},
    )
    return AgentRunCreatedResponse(
        run_id=run.id, status=run.status, name=configfile, monitor_id=monitor.id
    )


def session_run_view(
    db: Session,
    access: Access,
    session: AgentSession,
    run_id: uuid.UUID,
    *,
    log_lines: int,
) -> AgentRunStatusResponse:
    """Status of a run on the session's project, read from the DB only.

    The run's own flow keeps the row fresh (with the reconcile loop as crash
    net), so this never calls the backend. A run on another project is a 404,
    same as a missing one, to not leak it.
    """
    run = get_project_run(db, access.project, run_id)
    return build_run_view(run, session_id=session.id, log_lines=log_lines)


def cancel_session_run_action(
    db: Session, access: Access, session: AgentSession, run_id: uuid.UUID
) -> AgentRunCancelResponse:
    """Cancel a run this session dispatched, a 403 for any other run.

    A run a worker holds only gets the cancel flag and answers ``cancelled: true,
    cancelling: true``, a settled run answers ``cancelled: false``. A cancel that
    settled the row stops the backend job and sends the completion callback inline.
    """
    require(access, ProjectRole.EDITOR)
    run = get_project_run(db, access.project, run_id)
    outcome = control.cancel_session_run(db, access, run, session.id)
    if outcome is not None:
        if outcome.settled:
            control.stop_job(run.id)
            send_pending(outcome.callback)
        message = (
            "Agent run cancelled"
            if outcome.settled
            else "Agent run cancellation requested"
        )
        logger.info(message, extra={"run_id": str(run.id)})
    return AgentRunCancelResponse(
        run_id=run.id,
        status=run.status,
        cancelled=outcome is not None,
        cancelling=outcome is not None and not outcome.settled,
    )


async def clone_session_workflow(
    db: Session,
    access: Access,
    session: AgentSession,
    *,
    workflow: str | None,
    ref: str | None,
) -> AgentWorkflowClonedResponse:
    """Clone the session project's workflow into its workdir in the background."""
    require(access, ProjectRole.EDITOR)
    queued = await clone_project_workflow(db, access, workflow, ref)
    monitor = arm_monitor(
        db,
        session=session,
        kind=MonitorKind.TASK,
        subject_id=uuid.UUID(queued.task_id),
        name="workflow clone",
        message="Started workflow clone.",
    )
    return AgentWorkflowClonedResponse(task_id=queued.task_id, monitor_id=monitor.id)


async def submit_session_bundle(
    db: Session, access: Access, session: AgentSession, *, backend: str | None
) -> AgentBundleSubmitResponse:
    """Gate the session's bundle.yaml and dispatch it as a bundle run.

    The model and every input are read off the session's own artifacts. Backend
    selection is ``start_session_run``'s, ``submit_bundle`` then refuses anything
    but the local backend.
    """
    require(access, ProjectRole.EDITOR)
    run_backend = select_backend(get_user_backends(access.user, db), name=backend)
    run, index = await submit_bundle(
        db, access=access, session=session, backend=run_backend
    )
    manifest = read_manifest(access.project, session.id, index)
    name = f"bundle-o{index}"
    monitor = arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=name,
        message=f"Submitted bundle run {run.id} ({name}).",
    )
    logger.info(
        "Agent bundle submitted",
        extra={"run_id": str(run.id), "created_by": access.user.username},
    )
    return AgentBundleSubmitResponse(
        run_id=run.id,
        name=name,
        status=run.status,
        model=manifest["model"],
        configfile=manifest["configfile"],
        targets=manifest["targets"],
        manifest_path=f"{SESSION_RUNS_DIR}/{index}/{MANIFEST_NAME}",
        monitor_id=monitor.id,
    )


def arm_session_monitor(
    db: Session,
    access: Access,
    session: AgentSession,
    *,
    subject_id: uuid.UUID,
    timeout: int | None,
) -> MonitorResponse:
    """Arm a watch over a project run the session did not start, or a task the
    caller queued in an earlier turn. ``timeout`` is in seconds.
    """
    require(access, ProjectRole.EDITOR)
    if timeout is not None and not 1 <= timeout <= MONITOR_TIMEOUT_MAX:
        msg = f"timeout must be 1 to {MONITOR_TIMEOUT_MAX} seconds, got {timeout}"
        raise InvalidTurnArgumentError(msg)
    monitor = arm_by_subject(
        db,
        access=access,
        session=session,
        subject_id=subject_id,
        timeout=timedelta(seconds=timeout) if timeout is not None else None,
    )
    return to_response(monitor, monitor_run_status(db, monitor))


def session_live_run(db: Session, session: AgentSession) -> AgentLiveRunResponse:
    """The run blocking workdir writes on the session's project, if any."""
    run = live_run(db, session.project)
    if run is None:
        return AgentLiveRunResponse(
            run_id=None, status=None, name=None, cancellable=False
        )
    return AgentLiveRunResponse(
        run_id=run.id,
        status=run.status.value,
        name=run_label(run),
        cancellable=run.agent_session_id == session.id,
    )
