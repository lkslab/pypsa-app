"""What a turn's tools do to the session's project, as services over its ``Access``.

Writes open with the editor requirement, and run, workflow and bundle starts arm
the session's monitor over what they started.
"""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.models import MonitorKind, ProjectRole, Report
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.agent.monitors import (
    WORKFLOW_CLONE_NAME,
    arm_by_subject,
    arm_monitor,
    monitor_run_status,
    to_response,
)
from pypsa_app.backend.services.agent.results import (
    AgentBundleSubmitResponse,
    AgentLiveRunResponse,
    AgentReportList,
    AgentReportListItem,
    AgentReportResponse,
    AgentReportSaved,
    AgentRunCancelResponse,
    AgentRunCreatedResponse,
    AgentRunStatusResponse,
    AgentWorkflowClonedResponse,
)
from pypsa_app.backend.services.agent.run_view import build_run_view, get_project_run
from pypsa_app.backend.services.projects.workflow import clone_project_workflow
from pypsa_app.backend.services.reports import document
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.services.runs.access import get_user_backends, select_backend
from pypsa_app.backend.services.runs.callback import send_async
from pypsa_app.backend.services.runs.dispatch import (
    RunCreateParams,
    dispatch_run,
    resolve_run_target,
)
from pypsa_app.backend.services.runs.live import live_run, run_label
from pypsa_app.backend.services.study.submit import submit_bundle

if TYPE_CHECKING:
    import uuid
    from datetime import datetime

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession
    from pypsa_app.backend.schemas.agent import MonitorResponse
    from pypsa_app.backend.services.access.policy import Access

logger = logging.getLogger(__name__)

CONFIGFILE_MAX = 512
MONITOR_TIMEOUT_MAX = 7200


def _check_text(name: str, value: str, *, longest: int, shortest: int = 0) -> None:
    if not shortest <= len(value) <= longest:
        msg = f"{name} must be {shortest} to {longest} characters, got {len(value)}"
        raise UnprocessableError(msg)


class NoReportTargetError(UnprocessableError):
    """No report named and none focused, carrying the project's reports."""

    def __init__(self, candidates: list[document.ReportCandidate]) -> None:
        listing = document.candidate_listing(candidates)
        super().__init__(
            f"No report is focused (reports: {listing}); "
            "name one with the report argument, or ask the user which report."
        )
        self.candidates = candidates

    def extras(self) -> dict[str, Any]:
        return {"candidates": self.candidates}


def target_report(
    db: Session, access: Access, slug: str | None, focused: uuid.UUID | None
) -> Report:
    """The report a tool call addresses: the named slug, else the focused report.

    A focused report that is gone from the project counts as none focused.
    """
    if slug is not None:
        return document.resolve_report(db, access, slug)
    if focused is not None:
        report = db.get(Report, focused)
        if report is not None and report.project_id == access.project.id:
            return report
    raise NoReportTargetError(document.report_candidates(db, access))


_ATX_HEADING = re.compile(r"^ {0,3}#{1,6}[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*$")


def _first_heading(markdown: str) -> str | None:
    """The text of the first ATX heading of any level outside a code fence."""
    fence = False
    for line in markdown.splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        elif not fence and (m := _ATX_HEADING.match(line)) and m.group(1):
            return m.group(1)
    return None


def list_reports_action(db: Session, access: Access) -> AgentReportList:
    """The project's reports, newest first, each with its first heading."""
    return AgentReportList(
        reports=[
            AgentReportListItem(
                slug=r.slug,
                name=r.name,
                updated_at=r.updated_at,
                heading=_first_heading(r.markdown),
            )
            for r in document.project_reports(db, access)
        ]
    )


def create_report_action(db: Session, access: Access, name: str) -> AgentReportSaved:
    """Create an empty report, the editor requirement being the document's."""
    _check_text("name", name, shortest=1, longest=255)
    return AgentReportSaved.from_report(document.create_report(db, access, name, ""))


def read_report_action(
    db: Session, access: Access, slug: str | None, focused: uuid.UUID | None
) -> AgentReportResponse:
    """The addressed report, markdown plus the ``updated_at`` token a save must
    echo back. Project visibility is all it needs.
    """
    report = target_report(db, access, slug, focused)
    return AgentReportResponse.from_report(document.report_response(report, access))


def save_report_action(
    db: Session,
    access: Access,
    slug: str | None,
    focused: uuid.UUID | None,
    *,
    expected: datetime | None,
    markdown: str,
) -> AgentReportSaved:
    """Save the whole document of the addressed report.

    ``expected`` must match its ``updated_at``, else the conflict carries the
    current report.
    """
    report = target_report(db, access, slug, focused)
    saved = document.save_report(
        db, access, report, expected=expected, name=None, markdown=markdown
    )
    logger.info(
        "Agent report saved",
        extra={"report_id": str(saved.id), "created_by": access.user.username},
    )
    return AgentReportSaved.from_report(saved)


def edit_report_action(
    db: Session,
    access: Access,
    slug: str | None,
    focused: uuid.UUID | None,
    old: str,
    new: str,
) -> AgentReportResponse:
    """Replace one unique snippet of the addressed report, no token needed."""
    report = target_report(db, access, slug, focused)
    edited = document.edit_report(db, access, report, old, new)
    logger.info(
        "Agent report edited",
        extra={"report_id": str(edited.id), "created_by": access.user.username},
    )
    return AgentReportResponse.from_report(edited)


async def start_session_run(  # noqa: PLR0913 - the run tool's own arguments
    db: Session,
    access: Access,
    session: AgentSession,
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
    # JobCreate has no targets field, so targets ride snakemake_args behind a "--".
    args = ((snakemake_args or []) + (["--", *targets] if targets else [])) or None
    run_backend, workflow = resolve_run_target(
        db,
        access=access,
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
    job: int | None = None,
) -> AgentRunStatusResponse:
    """Status of a run on the session's project, read from the DB only.

    Never calls the backend. A run on another project is a 404, as a missing one is.
    """
    run = get_project_run(db, access.project, run_id, ancestors=True)
    return build_run_view(run, session_id=session.id, log_lines=log_lines, job=job)


async def cancel_session_run_action(
    db: Session, access: Access, session: AgentSession, run_id: uuid.UUID
) -> AgentRunCancelResponse:
    """Cancel a run this session dispatched, a 403 for any other run.

    A run a worker holds only gets the cancel flag and answers ``cancelling``.
    A cancel that settles the row stops the backend job and sends the callback inline.
    """
    require(access, ProjectRole.EDITOR)
    run = get_project_run(db, access.project, run_id)
    outcome = control.cancel_session_run(db, access, run, session.id)
    if outcome is not None:
        if outcome.settled:
            await control.stop_job(run.id)
            if outcome.callback is not None:
                await send_async(outcome.callback)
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
    await clone_project_workflow(db, access, workflow, ref)
    monitor = arm_monitor(
        db,
        session=session,
        kind=MonitorKind.CLONE,
        subject_id=access.project.id,
        name=WORKFLOW_CLONE_NAME,
        message="Started workflow clone.",
    )
    return AgentWorkflowClonedResponse(monitor_id=monitor.id)


async def submit_session_bundle(
    db: Session,
    access: Access,
    session: AgentSession,
    *,
    backend: str | None,
    require_review: bool,
) -> AgentBundleSubmitResponse:
    """Gate the open study's bundle and dispatch it as a study run.

    The model and every input are read off the study row. Backend selection is
    ``start_session_run``'s, ``submit_bundle`` then refuses anything but the
    local backend.
    """
    require(access, ProjectRole.EDITOR)
    run_backend = select_backend(get_user_backends(access.user, db), name=backend)
    submitted = await submit_bundle(
        db, access, session, run_backend, require_review=require_review
    )
    run = submitted.run
    name = f"bundle-o{submitted.ordinal}"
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
        configfile=run.configfile or "",
        targets=submitted.spec.targets,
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
        raise UnprocessableError(msg)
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
