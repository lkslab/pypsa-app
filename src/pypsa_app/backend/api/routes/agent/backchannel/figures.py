"""Agent figure storage and rendering."""

from collections.abc import Iterator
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
from pypsa_app.backend.models import Project
from pypsa_app.backend.schemas.agent import (
    AgentFigureCreatedResponse,
    AgentFigureRenderedResponse,
    FigureRenderRequest,
)
from pypsa_app.backend.services.agent.figures import FIGURE_MEDIA, store_figure
from pypsa_app.backend.services.agent.plots import (
    CARD_IDS,
    PlotError,
    cards_index,
    render_figure,
)
from pypsa_app.backend.services.project_workdir import WorkspaceNotReadyError
from pypsa_app.backend.settings import settings

router = APIRouter()


def _iter_upload_file(file: UploadFile, chunk_size: int = 8192) -> Iterator[bytes]:
    """Yield an incoming upload in chunks."""
    while chunk := file.file.read(chunk_size):
        yield chunk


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
    try:
        figure_id = store_figure(
            project,
            session.id,
            file.filename or "",
            _iter_upload_file(file),
            max_bytes,
        )
    except WorkspaceNotReadyError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        status = 413 if "too large" in str(exc) else 422
        raise HTTPException(status, str(exc)) from exc
    media_type = FIGURE_MEDIA[Path(figure_id).suffix]
    return AgentFigureCreatedResponse(
        figure_id=figure_id, name=name, caption=caption, media_type=media_type
    )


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
    try:
        rendered = render_figure(
            db,
            project,
            context.turn.session.id,
            plot_id=body.plot_id,
            params=body.params,
            source=body.source,
            reference=body.reference,
            slug=body.slug,
        )
    except PlotError as exc:
        raise HTTPException(422, str(exc)) from exc
    except WorkspaceNotReadyError as exc:
        raise HTTPException(409, str(exc)) from exc
    return AgentFigureRenderedResponse(**rendered.model_dump())
