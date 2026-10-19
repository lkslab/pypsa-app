"""What a turn's bundle tools do to the session: stage, submit and preview its bundle.

Stage and submit write and dispatch, so both open with the editor requirement; a
submit arms the run monitor that wakes the session once the run settles.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pypsa_app.backend.models import MonitorKind, ProjectRole
from pypsa_app.backend.policy import require
from pypsa_app.backend.services.agent.bundle import (
    BundleSubmission,
    preview_submission,
    stage_bundle,
    submit_bundle,
)
from pypsa_app.backend.services.agent.monitors import arm_monitor
from pypsa_app.backend.services.agent.results import (
    AgentBundlePreviewResponse,
    AgentBundleStageResponse,
    AgentBundleSubmitResponse,
    AgentSharedResources,
    AgentStagedFile,
    AgentVerifyPath,
)
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession
    from pypsa_app.backend.policy import Access
    from pypsa_app.backend.services.runs.backend_registry import BackendRegistry

logger = logging.getLogger(__name__)


def _staged_files(submission: BundleSubmission) -> list[AgentStagedFile]:
    return [AgentStagedFile.model_validate(f) for f in submission.staging.summary()]


def _shared_resources(submission: BundleSubmission) -> AgentSharedResources:
    sharing = submission.sharing
    return AgentSharedResources(
        policy=sharing.policy,
        exclude=list(sharing.exclude),
        reason=sharing.reason,
        unshared_keys=list(sharing.unshared_keys),
    )


def stage_session_bundle(
    db: Session,
    access: Access,
    session: AgentSession,
    registry: BackendRegistry,
    *,
    backend: str | None,
) -> AgentBundleStageResponse:
    """Gate the session's bundle.yaml and materialize its next submission
    without dispatching it, so the agent can dry-run the fold; a submit with
    the returned index runs it."""
    require(access, ProjectRole.EDITOR)
    staged = stage_bundle(
        db,
        access=access,
        session=session,
        registry=registry,
        backend_name=backend,
    )
    submission = staged.submission
    return AgentBundleStageResponse(
        submission=submission.index,
        model=submission.model,
        configfile=submission.configfile,
        scenarios_file=submission.scenarios_file,
        run_names=[spec.name for spec in submission.scenarios],
        targets=submission.targets,
        snakemake_args=submission.snakemake_args,
        shared_resources=_shared_resources(submission),
        manifest_path=staged.manifest_path,
        staged_files=_staged_files(submission),
        bundle_sha256=staged.bundle_sha,
    )


async def submit_session_bundle(
    db: Session,
    access: Access,
    session: AgentSession,
    registry: BackendRegistry,
    *,
    backend: str | None,
    submission: int | None,
) -> AgentBundleSubmitResponse:
    """Gate the session's bundle.yaml and dispatch its one run.

    The model, the frame and every scenario are read off the session's own
    artifacts. ``backend`` names one of the caller's own (None, the default one
    runs it), ``submission`` a submission `stage_session_bundle` materialized
    (None, one is staged and dispatched in one step).
    """
    require(access, ProjectRole.EDITOR)
    submitted = await submit_bundle(
        db,
        access=access,
        session=session,
        registry=registry,
        backend_name=backend,
        submission=submission,
    )
    run, folded = submitted.run, submitted.submission
    name = f"bundle-s{folded.index}"
    # The run monitor is what wakes the session once the run settles, so
    # the model halts its turn on this response instead of polling.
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
        extra={
            "run_id": str(run.id),
            "submission": folded.index,
            "created_by": access.user.username,
        },
    )
    return AgentBundleSubmitResponse(
        submission=folded.index,
        model=folded.model,
        run_id=run.id,
        name=name,
        status=run.status,
        configfile=folded.configfile,
        scenarios_file=folded.scenarios_file,
        run_names=[spec.name for spec in folded.scenarios],
        targets=folded.targets,
        shared_resources=_shared_resources(folded),
        manifest_path=submitted.manifest_path,
        staged_files=_staged_files(folded),
        monitor_id=monitor.id,
    )


def preview_session_bundle(
    access: Access, session: AgentSession
) -> AgentBundlePreviewResponse:
    """What submitting the session's bundle.yaml would dispatch, or why it
    would not: the gate's findings, and past the gate the folded base
    config, the scenarios file, the targets and the sharing decision.
    Dispatches nothing and writes nothing.
    """
    preview = preview_submission(access.project, session.id, settings.knowledge_path)
    submission = preview.submission
    if submission is None:
        return AgentBundlePreviewResponse(
            passed=False, findings=preview.verdict.findings
        )
    return AgentBundlePreviewResponse(
        passed=True,
        findings=preview.verdict.findings,
        submission=submission.index,
        model=submission.model,
        run_names=[spec.name for spec in submission.scenarios],
        config_text=submission.config_text,
        scenarios_text=submission.scenarios_text,
        targets=submission.targets,
        verify={
            spec.name: [
                AgentVerifyPath(stage=stage, path=path) for stage, path in spec.verify
            ]
            for spec in submission.scenarios
        },
        shared_resources=_shared_resources(submission),
        snakemake_args=submission.snakemake_args,
        staged_files=_staged_files(submission),
    )
