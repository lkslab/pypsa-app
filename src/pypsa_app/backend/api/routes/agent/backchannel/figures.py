"""Agent figure storage: upload, replace-in-place, and the session's listing."""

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
    AgentDrawFigureRequest,
    AgentFigureCreatedResponse,
    AgentFigureListed,
)
from pypsa_app.backend.services.agent.assumptions_figure import (
    show_assumptions,
    show_assumptions_catalogue,
)
from pypsa_app.backend.services.agent.figure_draw import draw_and_store
from pypsa_app.backend.services.agent.figures import (
    FIGURE_MEDIA,
    list_session_figures,
    store_figure,
)
from pypsa_app.backend.settings import settings

router = APIRouter()


@router.post("/figures", status_code=201)
def create_agent_figure(
    context: Annotated[TurnContext, Depends(require_editor)],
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
    project = context.project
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


@router.post("/figures/draw", status_code=201)
def draw_agent_figure(
    context: Annotated[TurnContext, Depends(require_editor)],
    body: AgentDrawFigureRequest,
) -> AgentFigureCreatedResponse:
    """Draw a results chart from the analyst's numbers through a figure template.

    The template owns the layout, so the model never writes an ECharts option
    for a standard chart; a refused payload is a 422 whose detail names what
    to fix. `figure_id` replaces a chart of this session in place.
    """
    session = context.turn.session
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    stored_id = draw_and_store(
        context.project,
        session.id,
        kind=body.kind,
        data=body.data,
        figure_id=body.figure_id,
        regions_file=body.regions_file,
        max_bytes=max_bytes,
    )
    return AgentFigureCreatedResponse(
        figure_id=stored_id,
        name=body.name,
        caption=body.caption,
        media_type=FIGURE_MEDIA[".json"],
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
