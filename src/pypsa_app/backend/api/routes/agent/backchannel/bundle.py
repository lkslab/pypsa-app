"""Agent bundle submission, its staging for a dry run, and its preview."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.backchannel_deps import (
    TurnContext,
    get_turn_context,
    require_editor,
)
from pypsa_app.backend.api.deps import get_backend_registry, get_db
from pypsa_app.backend.models import MonitorKind
from pypsa_app.backend.schemas.agent import (
    AgentBundlePreviewResponse,
    AgentBundleStageResponse,
    AgentBundleSubmitRequest,
    AgentBundleSubmitResponse,
    AgentSharedResources,
    AgentStagedFile,
    AgentVerifyPath,
)
from pypsa_app.backend.services.agent.bundle import (
    BundleSubmission,
    preview_submission,
    stage_bundle,
    submit_bundle,
)
from pypsa_app.backend.services.agent.monitors import arm_monitor
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

router = APIRouter()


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


@router.post("/bundle/stage", status_code=201)
def create_agent_bundle_stage(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
    registry: Annotated[BackendRegistry, Depends(get_backend_registry)],
    body: AgentBundleSubmitRequest | None = None,
) -> AgentBundleStageResponse:
    """Gate the session's bundle.yaml and materialize its next submission
    without dispatching it, so the agent can dry-run the fold; `submit` with
    the returned index runs it."""
    staged = stage_bundle(
        db,
        user=context.user,
        session=context.turn.session,
        project=context.project,
        registry=registry,
        backend_name=body.backend if body else None,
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


@router.post("/bundle/submit", status_code=201)
async def create_agent_bundle_submit(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(require_editor)],
    registry: Annotated[BackendRegistry, Depends(get_backend_registry)],
    body: AgentBundleSubmitRequest | None = None,
) -> AgentBundleSubmitResponse:
    """Gate the session's bundle.yaml and dispatch its one run.

    The model, the frame and every scenario are read off the session's own
    artifacts, never handed in by the caller. The body names at most the
    backend, one of the caller's own (omitted, the default one runs it), and
    the index of a submission `stage` materialized (omitted, one is staged
    and dispatched in one step).
    """
    user = context.user
    session = context.turn.session
    project = context.project

    submitted = await submit_bundle(
        db,
        user=user,
        session=session,
        project=project,
        registry=registry,
        backend_name=body.backend if body else None,
        submission=body.submission if body else None,
    )
    run, submission = submitted.run, submitted.submission
    name = f"bundle-s{submission.index}"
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
            "submission": submission.index,
            "created_by": user.username,
        },
    )
    return AgentBundleSubmitResponse(
        submission=submission.index,
        model=submission.model,
        run_id=run.id,
        name=name,
        status=run.status,
        configfile=submission.configfile,
        scenarios_file=submission.scenarios_file,
        run_names=[spec.name for spec in submission.scenarios],
        targets=submission.targets,
        shared_resources=_shared_resources(submission),
        manifest_path=submitted.manifest_path,
        staged_files=_staged_files(submission),
        monitor_id=monitor.id,
    )


@router.get("/bundle/preview")
def get_agent_bundle_preview(
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentBundlePreviewResponse:
    """What submitting the session's bundle.yaml would dispatch, or why it
    would not: the gate's findings, and past the gate the folded base
    config, the scenarios file, the targets and the sharing decision.
    Dispatches nothing and writes nothing.
    """
    project = context.project
    preview = preview_submission(
        project, context.turn.session.id, settings.knowledge_path
    )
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
