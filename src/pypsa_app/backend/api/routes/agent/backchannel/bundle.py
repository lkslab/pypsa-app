"""Agent bundle submission and its preview."""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
    session_project,
)
from pypsa_app.backend.schemas.agent import (
    AgentBundlePreviewResponse,
    AgentBundleSubmitResponse,
    AgentSharedResources,
    AgentVerifyPath,
)
from pypsa_app.backend.services.agent.bundle import (
    BundleSubmission,
    preview_submission,
    submit_bundle,
)
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

router = APIRouter()


def _shared_resources(submission: BundleSubmission) -> AgentSharedResources:
    sharing = submission.sharing
    return AgentSharedResources(
        policy=sharing.policy,
        exclude=list(sharing.exclude),
        reason=sharing.reason,
        unshared_keys=list(sharing.unshared_keys),
    )


@router.post("/bundle/submit", status_code=201)
async def create_agent_bundle_submit(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentBundleSubmitResponse:
    """Gate the session's bundle.yaml and dispatch its one run.

    No request body. The model, the frame and every scenario are read off
    the session's own artifacts, never handed in by the caller.
    """
    user = context.user
    session = context.turn.session
    project = session_project(db, context)

    submitted = await submit_bundle(db, user=user, session=session, project=project)
    run, submission = submitted.run, submitted.submission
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
        name=f"bundle-s{submission.index}",
        status=run.status,
        configfile=submission.configfile,
        scenarios_file=submission.scenarios_file,
        run_names=[spec.name for spec in submission.scenarios],
        targets=submission.targets,
        shared_resources=_shared_resources(submission),
        manifest_path=submitted.manifest_path,
    )


@router.get("/bundle/preview")
def get_agent_bundle_preview(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentBundlePreviewResponse:
    """What submitting the session's bundle.yaml would dispatch, or why it
    would not: the gate's findings, and past the gate the folded base
    config, the scenarios file, the targets and the sharing decision.
    Dispatches nothing and writes nothing.
    """
    project = session_project(db, context)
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
    )
