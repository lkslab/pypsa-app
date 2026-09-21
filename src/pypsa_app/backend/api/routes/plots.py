"""The plot registry's two synchronous routes: discovery and render.

Both HTTP-only concerns - the registry lookup, param validation and the
actual compute all live in `services.plots`.
"""

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_active_user, get_db, viewable_network
from pypsa_app.backend.models import User
from pypsa_app.backend.ratelimit import rate_limit_expensive
from pypsa_app.backend.schemas.plots import (
    PlotBatchError,
    PlotBatchItem,
    PlotBatchRequest,
    PlotBatchResponse,
    PlotFrameDefaults,
    PlotFramePayload,
    PlotKindInfo,
    PlotKindsResponse,
    PlotRenderRequest,
    PlotRenderResponse,
)
from pypsa_app.backend.services.plots.base import BatchItemResult
from pypsa_app.backend.services.plots.service import (
    ResolvedBatchSpec,
    kind_infos,
    render_batch,
    render_plot,
)

router = APIRouter()


@router.get("/kinds")
def get_plot_kinds() -> PlotKindsResponse:
    """Every registered plot kind, with its own param fields."""
    return PlotKindsResponse(kinds=[PlotKindInfo(**info) for info in kind_infos()])


@router.post("/render", dependencies=[Depends(rate_limit_expensive)])
def post_plot_render(
    body: PlotRenderRequest,
    db: Annotated[Session, Depends(get_db)],
    user: Annotated[User, Depends(get_active_user)],
) -> PlotRenderResponse:
    """Render one chart for one network, computed fresh from its record.

    Deliberately does not pre-check `network.record_missing` the way the
    other network routes do: that stat would run on every call, including a
    cache hit, defeating the cache's own guarantee that a hit never touches
    the record. `render_plot`'s compute closure checks it instead, so the
    check only happens on a miss - see `RecordMissingError`.
    """
    network = viewable_network(db, user, body.network_id)
    if network is None:
        raise HTTPException(404, "Network not found")

    result = render_plot(Path(network.record_path), body.kind, body.params)
    return _to_render_response(result, body.network_id)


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


def _to_render_response(
    result: Mapping[str, Any], network_id: UUID
) -> PlotRenderResponse:
    """A service `RenderResult` plus the network id the route already knows."""
    return PlotRenderResponse(
        kind=result["kind"],
        network_id=network_id,
        chart=result["chart"],
        params=result["params"],
        option=result["option"],
        frame=PlotFramePayload(**result["frame"]),
        frame_defaults=PlotFrameDefaults(**result["frame_defaults"]),
    )


def _to_batch_item(raw: BatchItemResult, network_id: UUID) -> PlotBatchItem:
    if "error" in raw:
        return PlotBatchItem(error=PlotBatchError(**raw["error"]))
    return PlotBatchItem(ok=_to_render_response(raw["ok"], network_id))
