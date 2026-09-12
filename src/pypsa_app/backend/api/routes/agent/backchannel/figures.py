"""Agent figure storage: upload, replace-in-place, and the session's listing."""

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
)
from pypsa_app.backend.api.utils.streaming import iter_upload_file
from pypsa_app.backend.models import Project
from pypsa_app.backend.schemas.agent import (
    AgentAssumptionsFigureResponse,
    AgentAssumptionsRequest,
    AgentFigureCreatedResponse,
    AgentFigureListed,
)
from pypsa_app.backend.services.agent.assumptions_figure import show_assumptions
from pypsa_app.backend.services.agent.figures import (
    FIGURE_MEDIA,
    list_session_figures,
    store_figure,
)
from pypsa_app.backend.settings import settings

router = APIRouter()


@router.post("/figures", status_code=201)
def create_agent_figure(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
    file: UploadFile,
    name: Annotated[str, Form(min_length=1, max_length=255)],
    caption: Annotated[str, Form(max_length=2000)] = "",
    figure_id: Annotated[str | None, Form()] = None,
) -> AgentFigureCreatedResponse:
    """Store a figure a turn produced, under the session's app-owned dir.

    `figure_id` replaces that chart artifact in place instead of minting a
    new id, the edit path for a `figure.json` re-attach.
    """
    session = context.turn.session
    project = (
        db.get(Project, session.project_id) if session.project_id is not None else None
    )
    if project is None:
        raise HTTPException(409, "Figures need a project")
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    stored_id = store_figure(
        project,
        session.id,
        file.filename or "",
        iter_upload_file(file),
        max_bytes,
        replace=figure_id,
    )
    media_type = FIGURE_MEDIA[Path(stored_id).suffix]
    return AgentFigureCreatedResponse(
        figure_id=stored_id, name=name, caption=caption, media_type=media_type
    )


@router.post("/figures/assumptions", status_code=201)
def create_assumptions_figure(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
    body: AgentAssumptionsRequest,
) -> AgentAssumptionsFigureResponse:
    """Draw the techno-economic sign-off chart from the workflow's cost data.

    The app computes and stores the figure itself, so the consultant shows
    numbers the run will use without authoring a chart or running anything.
    """
    session = context.turn.session
    project = (
        db.get(Project, session.project_id) if session.project_id is not None else None
    )
    if project is None:
        raise HTTPException(409, "Figures need a project")
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    result = show_assumptions(
        project,
        session.id,
        technologies=body.technologies,
        horizons=body.horizons,
        max_bytes=max_bytes,
    )
    return AgentAssumptionsFigureResponse(**result)


@router.get("/figures")
def list_agent_figures(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> list[AgentFigureListed]:
    """Every figure the session has attached so far, oldest first.

    What the report writer embeds: each entry carries the figure id its
    markdown embed names and the name it was attached under, the report
    anchor id for a results chart.
    """
    return [
        AgentFigureListed(**figure)
        for figure in list_session_figures(db, context.turn.session.id)
    ]
