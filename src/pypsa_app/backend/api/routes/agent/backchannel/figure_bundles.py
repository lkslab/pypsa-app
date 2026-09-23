"""Custom figure bundles, uploaded over the back channel and served by the
project route (`api/routes/projects.py`) and here alike.

`generate.py` is stored verbatim and never executed in this process -- the
sandbox script runner (a later task) is what runs it.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile
from fastapi.exceptions import RequestValidationError
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_db
from pypsa_app.backend.api.routes.agent.backchannel.auth import (
    TurnContext,
    get_turn_context,
    require_editor,
)
from pypsa_app.backend.models import Network
from pypsa_app.backend.schemas.figures import (
    AgentFigureBundleCreate,
    AgentFigureBundleDetail,
    AgentFigureBundleResponse,
    FigureMetaResponse,
)
from pypsa_app.backend.services.figure_bundles import (
    FIGURE_JSON_MAX_BYTES,
    SCRIPT_MAX_CHARS,
    FigureMeta,
    create_bundle,
    figure_directive,
    read_bundle,
    replace_figure_json,
)

router = APIRouter()


def _resolve_networks(
    db: Session, project_id: UUID, network_ids: list[UUID]
) -> list[UUID] | str:
    """Every id must belong to the caller's project. An empty list is the
    "custom" sentinel a script-authored figure with no source network uses."""
    if not network_ids:
        return "custom"
    found = set(
        db.scalars(
            select(Network.id).where(
                Network.id.in_(network_ids), Network.project_id == project_id
            )
        )
    )
    if any(nid not in found for nid in network_ids):
        raise HTTPException(404, "Network not found")
    return network_ids


@router.post("/project-figures", status_code=201)
def create_project_figure_bundle(
    context: Annotated[TurnContext, Depends(require_editor)],
    db: Annotated[Session, Depends(get_db)],
    file: UploadFile,
    script: Annotated[str, Form(max_length=SCRIPT_MAX_CHARS)],
    meta: Annotated[str, Form()],
) -> AgentFigureBundleResponse:
    """Store a new bundle under the session's project.

    `meta` is the `AgentFigureBundleCreate` shape as a JSON string (a plain
    multipart field can't carry a nested object). `file` is the figure.json
    bytes, capped independently of the network-upload limit -- see
    `FIGURE_JSON_MAX_BYTES`.
    """
    try:
        body = AgentFigureBundleCreate.model_validate_json(meta)
    except ValidationError as exc:
        # A malformed `meta` field is a client error like any other body
        # validation failure, not an uncaught exception -- raising the same
        # type FastAPI itself raises for a bad request body gets the usual
        # 422 shape instead of a 500. The loc is prefixed with ("body",
        # "meta", ...) so it names the multipart field that actually failed,
        # not a bare top-level field name that doesn't exist in this request.
        raise RequestValidationError(
            [
                {**e, "loc": ("body", "meta", *e["loc"])}
                for e in exc.errors(include_url=False)
            ]
        ) from exc
    networks = _resolve_networks(db, context.project.id, body.networks)
    figure_json = file.file.read(FIGURE_JSON_MAX_BYTES + 1)
    figure_id = create_bundle(
        context.project,
        figure_json=figure_json,
        script=script,
        meta=FigureMeta(
            title=body.title,
            subtitle=body.subtitle,
            caption=body.caption,
            source=body.source,
            networks=networks,
            session_id=context.turn.session_id,
        ),
    )
    return AgentFigureBundleResponse(
        figure_id=figure_id,
        project_id=context.project.id,
        title=body.title,
        directive=figure_directive(figure_id),
    )


@router.get("/project-figures/{figure_id}")
def get_project_figure_bundle(
    figure_id: str,
    context: Annotated[TurnContext, Depends(get_turn_context)],
) -> AgentFigureBundleDetail:
    """A bundle's script and meta, viewer access."""
    bundle = read_bundle(context.project, figure_id)
    return AgentFigureBundleDetail(
        figure_id=bundle.figure_id,
        script=bundle.script,
        meta=FigureMetaResponse(**bundle.meta.model_dump()),
    )


@router.put("/project-figures/{figure_id}")
def replace_project_figure_bundle(
    figure_id: str,
    context: Annotated[TurnContext, Depends(require_editor)],
    file: UploadFile,
) -> AgentFigureBundleResponse:
    """Replace a bundle's figure.json in place, keeping its script and id."""
    figure_json = file.file.read(FIGURE_JSON_MAX_BYTES + 1)
    meta = replace_figure_json(context.project, figure_id, figure_json)
    return AgentFigureBundleResponse(
        figure_id=figure_id,
        project_id=context.project.id,
        title=meta.title,
        directive=figure_directive(figure_id),
    )
