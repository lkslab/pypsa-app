"""Agent figure storage and rendering."""

from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
    session_project,
)
from pypsa_app.backend.api.utils.streaming import iter_upload_file
from pypsa_app.backend.models import Project
from pypsa_app.backend.schemas.agent import (
    AgentFigureCreatedResponse,
    AgentFigureRenderedResponse,
    FigureRenderRequest,
)
from pypsa_app.backend.services.agent.figures import FIGURE_MEDIA, store_figure
from pypsa_app.backend.services.agent.plots import (
    CARD_IDS,
    cards_index,
    list_rendered_figures,
    render_figure,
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
) -> AgentFigureCreatedResponse:
    """Store a figure a turn produced, under the session's app-owned dir."""
    session = context.turn.session
    project = (
        db.get(Project, session.project_id) if session.project_id is not None else None
    )
    if project is None:
        raise HTTPException(409, "Figures need a project")
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    figure_id = store_figure(
        project,
        session.id,
        file.filename or "",
        iter_upload_file(file),
        max_bytes,
    )
    media_type = FIGURE_MEDIA[Path(figure_id).suffix]
    return AgentFigureCreatedResponse(
        figure_id=figure_id, name=name, caption=caption, media_type=media_type
    )


@router.get("/figures")
def list_agent_figures(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> list[AgentFigureRenderedResponse]:
    """Every card the session has rendered so far, in index order.

    What the report writer embeds: each entry carries the figure id its
    markdown embed names, the plot id and params the report contract
    matches, and the source a Results figure must cite.
    """
    project = session_project(db, context)
    return [
        AgentFigureRenderedResponse(**figure.model_dump())
        for figure in list_rendered_figures(project, context.turn.session.id)
    ]


@router.get("/figures/cards")
def list_agent_figure_cards(
    _context: Annotated[TurnContext, Depends(get_turn_context)],
) -> dict[str, Any]:
    """The plot library's card ids and its README, the plotter tool's routing table."""
    return {"cards": sorted(CARD_IDS), "index": cards_index()}


@router.post("/figures/render", status_code=201)
def render_agent_figure(
    body: FigureRenderRequest,
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentFigureRenderedResponse:
    """Render a plot card into the session's figures dir."""
    project = session_project(db, context)
    rendered = render_figure(
        db,
        project,
        context.turn.session.id,
        plot_id=body.plot_id,
        params=body.params,
        sources=body.sources,
        reference=body.reference,
        slug=body.slug,
    )
    return AgentFigureRenderedResponse(**rendered.model_dump())
