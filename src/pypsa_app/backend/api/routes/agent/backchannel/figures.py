"""Session figures: a static image a turn attaches, and the assumptions chart.

A chart drawn for a report is a project figure bundle instead
(`figure_bundles.py`); what lands here is served only under the session.
"""

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Form, HTTPException, Query, UploadFile
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
    require_editor,
)
from pypsa_app.backend.api.utils.streaming import iter_upload_file
from pypsa_app.backend.models import Project
from pypsa_app.backend.schemas.agent import (
    AgentAssumptionsCatalogueResponse,
    AgentAssumptionsFigureResponse,
    AgentAssumptionsRequest,
    AgentFigureCreatedResponse,
)
from pypsa_app.backend.services.agent.assumptions_figure import (
    show_assumptions,
    show_assumptions_catalogue,
)
from pypsa_app.backend.services.agent.figures import FIGURE_MEDIA, store_figure
from pypsa_app.backend.settings import settings

router = APIRouter()


@router.post("/figures", status_code=201)
def create_agent_figure(
    context: Annotated[TurnContext, Depends(require_editor)],
    file: UploadFile,
    name: Annotated[str, Form(min_length=1, max_length=255)],
    caption: Annotated[str, Form(max_length=2000)] = "",
) -> AgentFigureCreatedResponse:
    """Store a figure a turn produced, under the session's app-owned dir."""
    session = context.turn.session
    project = context.project
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    stored_id = store_figure(
        project, session.id, file.filename or "", iter_upload_file(file), max_bytes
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
    project = _session_project(db, session.project_id)
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    result = show_assumptions(
        project,
        session.id,
        technologies=body.technologies,
        horizons=body.horizons,
        plan=body.plan,
        max_bytes=max_bytes,
    )
    return AgentAssumptionsFigureResponse(**result)


@router.get("/figures/assumptions/catalogue")
def get_assumptions_catalogue(
    db: Annotated[Session, Depends(get_db)],
    context: Annotated[TurnContext, Depends(get_turn_context)],
    horizons: Annotated[list[int] | None, Query(max_length=8)] = None,
) -> AgentAssumptionsCatalogueResponse:
    """The cost rows a plan may name for the horizons, and the default plan.

    What the assumptions planner chooses from before the consultant's tool
    draws; the same data the draw reads.
    """
    session = context.turn.session
    project = _session_project(db, session.project_id)
    result = show_assumptions_catalogue(project, session.id, horizons=horizons)
    return AgentAssumptionsCatalogueResponse(**result)


def _session_project(db: Session, project_id: object) -> Project:
    project = db.get(Project, project_id) if project_id is not None else None
    if project is None:
        raise HTTPException(409, "Figures need a project")
    return project
