"""Agent session artifact read/write/edit."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
    session_project,
)
from pypsa_app.backend.referee.verdict import Stage
from pypsa_app.backend.schemas.agent import AgentArtifactCheckResponse
from pypsa_app.backend.schemas.artifacts import (
    ArtifactContent,
    ArtifactEdit,
    ArtifactVerdict,
    ArtifactWrite,
)
from pypsa_app.backend.services.agent.artifacts import (
    check_artifacts,
    edit_artifact,
    read_artifact,
    write_artifact,
)
from pypsa_app.backend.services.agent.bundle import oracle_run_ids
from pypsa_app.backend.services.agent.stage import study_stage

router = APIRouter()


@router.get("/artifacts/check")
def check_agent_artifacts(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
    stage: Stage = "scoping",
) -> AgentArtifactCheckResponse:
    """Run the report and tracker checks at stage. Read-only, scaffolds on first read.

    Registered ahead of ``/artifacts/{name}`` so "check" is never swallowed as
    an artifact name. ``run_prefixes`` is only looked up for stage
    ``post-oracle``: the run ids of the session's newest settled bundle
    submission, empty when none has settled.
    """
    project = session_project(db, context)
    session = context.turn.session
    run_prefixes = oracle_run_ids(db, session.id) if stage == "post-oracle" else []
    verdicts = check_artifacts(project, session.id, stage, run_prefixes)
    report = verdicts["report.md"]
    tracker = verdicts["tracker.yaml"]
    return AgentArtifactCheckResponse(
        stage=stage,
        run_prefixes=run_prefixes,
        report=report,
        tracker=tracker,
        passed=not report.failed and not tracker.failed,
    )


@router.get("/artifacts/{name}")
def get_agent_artifact(
    name: str,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> ArtifactContent:
    """Read a session artifact, scaffolding report.md/tracker.yaml on first read."""
    project = session_project(db, context)
    content = read_artifact(project, context.turn.session.id, name)
    return ArtifactContent(name=name, content=content)


@router.put("/artifacts/{name}")
def put_agent_artifact(
    name: str,
    body: ArtifactWrite,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> ArtifactVerdict:
    """Write a session artifact and run its referee check at the study's stage.

    Persists regardless of the verdict.
    """
    project = session_project(db, context)
    session_id = context.turn.session.id
    stage = study_stage(db, project, session_id)
    verdict = write_artifact(project, session_id, name, body.content, stage)
    return ArtifactVerdict(name=name, verdict=verdict)


@router.post("/artifacts/{name}/edit")
def edit_agent_artifact(
    name: str,
    body: ArtifactEdit,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> ArtifactVerdict:
    """Replace the unique occurrence of old_string, then check at the study's stage."""
    project = session_project(db, context)
    session_id = context.turn.session.id
    stage = study_stage(db, project, session_id)
    verdict = edit_artifact(
        project,
        session_id,
        name,
        body.old_string,
        body.new_string,
        stage,
    )
    return ArtifactVerdict(name=name, verdict=verdict)
