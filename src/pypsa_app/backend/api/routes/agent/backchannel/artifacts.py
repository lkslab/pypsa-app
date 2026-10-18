"""Agent session artifact read/write/edit."""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.backchannel_deps import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.api.deps import get_db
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

router = APIRouter()


@router.get("/artifacts/check")
def check_agent_artifacts(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentArtifactCheckResponse:
    """Run the specs check at the session's derived stage. Read-only, scaffolds
    on first read.

    Registered ahead of ``/artifacts/{name}`` so "check" is never swallowed as
    an artifact name.
    """
    return check_artifacts(db, context.turn.session)


@router.get("/artifacts/{name}")
def get_agent_artifact(
    name: str,
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> ArtifactContent:
    """Read a session artifact, scaffolding specs.yaml on first read."""
    content = read_artifact(context.turn.session, name)
    return ArtifactContent(name=name, content=content)


@router.put("/artifacts/{name}")
def put_agent_artifact(
    name: str,
    body: ArtifactWrite,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> ArtifactVerdict:
    """Write a session artifact and run its referee check. Persists regardless."""
    verdict = write_artifact(
        db, context.access, context.turn.session, name, body.content
    )
    return ArtifactVerdict(name=name, verdict=verdict)


@router.post("/artifacts/{name}/edit")
def edit_agent_artifact(
    name: str,
    body: ArtifactEdit,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> ArtifactVerdict:
    """Replace the unique occurrence of old_string, then run the referee check."""
    verdict = edit_artifact(
        db,
        context.access,
        context.turn.session,
        name,
        body.old_string,
        body.new_string,
    )
    return ArtifactVerdict(name=name, verdict=verdict)
