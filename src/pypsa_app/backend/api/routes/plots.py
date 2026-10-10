"""The plot registry's two synchronous routes: discovery and render.

Both HTTP-only concerns - the registry lookup, param validation and the
actual compute all live in `services.plots`.
"""

from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import (
    get_active_user,
    get_db,
    get_viewable_network_or_404,
    viewable_network,
)
from pypsa_app.backend.api.utils.plots import to_render_response
from pypsa_app.backend.auth.credentials import SCOPED_CREDENTIAL_ROUTE, credential_scope
from pypsa_app.backend.models import User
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
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
    scope: Annotated[UUID | None, Depends(credential_scope)],
) -> PlotRenderResponse:
    """Render one chart for one network, computed fresh from its record.

    Deliberately does not pre-check `network.record_missing` the way the
    other network routes do: that stat would run on every call, including a
    cache hit, defeating the cache's own guarantee that a hit never touches
    the record. `render_plot`'s compute closure checks it instead, so the
    check only happens on a miss - see `RecordMissingError`.
    """
    network = get_viewable_network_or_404(db, user, body.network_id, scope=scope)

    result = render_plot(Path(network.record_path), body.kind, body.params)
    return PlotRenderResponse(
        # dict(base), not model_dump(): the fields are already validated
        # model instances, so this skips a redundant O(rows) re-validation.
        **dict(to_render_response(result, body.network_id)),
        directive=plot_directive(result["kind"], body.network_id, result["params"]),
    )


@router.post("/batch", dependencies=[Depends(rate_limit_expensive)])
def post_plot_batch(
    body: PlotBatchRequest,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> PlotBatchResponse:
    """Render every spec in one request, each spec's failure kept to itself."""
    record_paths: dict[UUID, Path | None] = {}
    for network_id in {spec.network_id for spec in body.specs}:
        network = viewable_network(db, user, network_id)
        record_paths[network_id] = (
            None
            if network is None or network.record_missing
            else Path(network.record_path)
        )

    resolved: list[ResolvedBatchSpec] = [
        ResolvedBatchSpec(
            key=spec.key,
            kind=spec.kind,
            params=spec.params,
            network_id=spec.network_id,
            record_path=record_paths[spec.network_id],
        )
        for spec in body.specs
    ]

    raw_results = render_batch(resolved)
    return PlotBatchResponse(
        results={
            spec.key: _to_batch_item(raw_results[spec.key], spec.network_id)
            for spec in body.specs
        }
    )


def _to_batch_item(raw: BatchItemResult, network_id: UUID) -> PlotBatchItem:
    if "error" in raw:
        return PlotBatchItem(error=PlotBatchError(**raw["error"]))
    return PlotBatchItem(ok=to_render_response(raw["ok"], network_id))
