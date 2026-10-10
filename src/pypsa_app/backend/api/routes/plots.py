"""The plot registry's two synchronous routes: discovery and render.

Both HTTP-only concerns - the registry lookup, param validation and the
actual compute all live in `services.plots`.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_active_user, get_db, resolve_body_project
from pypsa_app.backend.api.utils.plots import to_render_response
from pypsa_app.backend.auth.credentials import SCOPED_CREDENTIAL_ROUTE
from pypsa_app.backend.models import ProjectRole, User
from pypsa_app.backend.ratelimit import rate_limit_expensive
from pypsa_app.backend.schemas.plots import (
    PlotBatchError,
    PlotBatchItem,
    PlotBatchRequest,
    PlotBatchResponse,
    PlotKindInfo,
    PlotKindsResponse,
    PlotRenderRequest,
    PlotRenderResponse,
)
from pypsa_app.backend.services.networks.store import optional_network, require_network
from pypsa_app.backend.services.plots.base import BatchItemResult
from pypsa_app.backend.services.plots.service import (
    ResolvedBatchSpec,
    kind_infos,
    plot_directive,
    render_batch,
    render_plot,
)

router = APIRouter()


@router.get("/kinds")
def get_plot_kinds() -> PlotKindsResponse:
    """Every registered plot kind, with its own param fields."""
    return PlotKindsResponse(kinds=[PlotKindInfo(**info) for info in kind_infos()])


@router.post(
    "/render",
    dependencies=[Depends(rate_limit_expensive)],
    openapi_extra=SCOPED_CREDENTIAL_ROUTE,
)
def post_plot_render(
    body: PlotRenderRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> PlotRenderResponse:
    """Render one chart for one network, computed fresh from its record.

    Deliberately does not stat the record's contents before the cache lookup,
    so a cache hit never opens the record. `render_plot`'s compute closure
    checks for it instead, so the check only happens on a miss - see
    `RecordMissingError`.
    """
    project = resolve_body_project(
        db, user, body.project_id, ProjectRole.VIEWER, request=request
    )
    record_dir = require_network(project, body.network)

    result = render_plot(record_dir, body.kind, body.params)
    return PlotRenderResponse(
        # dict() skips the O(rows) re-validation model_dump() would redo.
        **dict(to_render_response(result, body.network)),
        directive=plot_directive(result["kind"], body.network, result["params"]),
    )


@router.post("/batch", dependencies=[Depends(rate_limit_expensive)])
def post_plot_batch(
    body: PlotBatchRequest,
    request: Request,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> PlotBatchResponse:
    """Render every spec in one request, each spec's failure kept to itself."""
    project = resolve_body_project(
        db, user, body.project_id, ProjectRole.VIEWER, request=request
    )
    resolved: list[ResolvedBatchSpec] = [
        ResolvedBatchSpec(
            key=spec.key,
            kind=spec.kind,
            params=spec.params,
            network=spec.network,
            record_path=optional_network(project, spec.network),
        )
        for spec in body.specs
    ]

    raw_results = render_batch(resolved)
    return PlotBatchResponse(
        results={
            spec.key: _to_batch_item(raw_results[spec.key], spec.network)
            for spec in body.specs
        }
    )


def _to_batch_item(raw: BatchItemResult, network: str) -> PlotBatchItem:
    if "error" in raw:
        return PlotBatchItem(error=PlotBatchError(**raw["error"]))
    return PlotBatchItem(ok=to_render_response(raw["ok"], network))
