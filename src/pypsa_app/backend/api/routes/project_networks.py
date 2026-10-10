"""A project's networks: the listing, and every read keyed by record path.

Each route takes the record's project-relative `path` as a query parameter, so
a path with slashes needs no encoding into the URL.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.api.deps import Authorized, get_db, require_project
from pypsa_app.backend.api.utils.streaming import iter_upload_file
from pypsa_app.backend.auth.credentials import SCOPED_CREDENTIAL_ROUTE
from pypsa_app.backend.kernel.record_views import component_page
from pypsa_app.backend.models import Project, ProjectRole
from pypsa_app.backend.pagination import PaginationParams
from pypsa_app.backend.ratelimit import rate_limit_expensive
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.network import (
    ComponentDataResponse,
    MapFramesResponse,
    MapGeoResponse,
    MapMetricsResponse,
    MapSnapshotsResponse,
    MapSourcesResponse,
    NetworkDetail,
    NetworkUploadUrlRequest,
    ProjectNetworkListResponse,
    SourceValuesResponse,
)
from pypsa_app.backend.schemas.task import TaskQueuedResponse
from pypsa_app.backend.services.map.catalog import (
    network_map_sources,
    network_source_values,
)
from pypsa_app.backend.services.map.frames import network_map_frames
from pypsa_app.backend.services.map.metrics import network_map_metrics
from pypsa_app.backend.services.networks.export import (
    export_filename,
    export_netcdf,
)
from pypsa_app.backend.services.networks.store import (
    delete_network,
    network_detail,
    require_network,
    stage_upload_file,
    stage_upload_url,
)
from pypsa_app.backend.services.statistics.geo import network_map
from pypsa_app.backend.services.statistics.time import Step, network_map_snapshots
from pypsa_app.backend.settings import settings
from pypsa_app.backend.tasks.conversions import list_networks, queue_upload

router = APIRouter()

NetworkPath = Annotated[
    str, Query(description="The network record's path inside the project's workdir")
]


@router.get("/{project_id}/networks", openapi_extra=SCOPED_CREDENTIAL_ROUTE)
async def list_project_networks(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    db: Annotated[Session, Depends(get_db)],
) -> ProjectNetworkListResponse:
    """List the project's networks, converting any new or changed network file."""
    return ProjectNetworkListResponse(data=await list_networks(db, auth.model))


@router.post("/{project_id}/networks/upload", status_code=202)
async def upload_network(
    auth: Annotated[Authorized[Project], Depends(require_project(ProjectRole.EDITOR))],
    db: Annotated[Session, Depends(get_db)],
    file: UploadFile,
) -> TaskQueuedResponse:
    """Accept a network file (`.nc`, `.h5`, `.xlsx`) and convert it into a record
    in the project's `networks/` folder in the background.
    """
    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    upload_id = await run_in_threadpool(
        stage_upload_file,
        db,
        auth.model,
        file.filename or "",
        iter_upload_file(file),
        max_bytes,
    )
    return await queue_upload(db, auth.user, auth.model, upload_id)


@router.post("/{project_id}/networks/upload-url", status_code=202)
async def upload_network_from_url(
    auth: Annotated[Authorized[Project], Depends(require_project(ProjectRole.EDITOR))],
    db: Annotated[Session, Depends(get_db)],
    body: NetworkUploadUrlRequest,
) -> TaskQueuedResponse:
    """Download a network file from a URL and convert it into a record in the
    project's `networks/` folder in the background.
    """
    url = str(body.url)
    upload_id = await run_in_threadpool(stage_upload_url, db, auth.model, url)
    return await queue_upload(db, auth.user, auth.model, upload_id, url=url)


@router.get("/{project_id}/networks/detail")
def get_project_network(
    auth: Annotated[Authorized[Project], Depends(require_project())], path: NetworkPath
) -> NetworkDetail:
    """One network's entry with the headline facts its record carries."""
    role = auth.access.role
    if role is None:  # pragma: no cover - require_project resolved a role
        raise AssertionError
    return network_detail(auth.model, path, role)


@router.get("/{project_id}/networks/components/{component_name}")
def get_component_data(
    component_name: str,
    auth: Annotated[Authorized[Project], Depends(require_project())],
    path: NetworkPath,
    pagination: Annotated[PaginationParams, Depends()],
    search: Annotated[str | None, Query()] = None,
    name_eq: Annotated[str | None, Query()] = None,
) -> ComponentDataResponse:
    """One page of a component's static table, read straight from the record.

    No network is built for this. The record answers the page out of parquet.
    """
    page = component_page(
        require_network(auth.model, path),
        component_name,
        offset=pagination.offset,
        limit=pagination.limit,
        sort_by=pagination.sort_by,
        # None means "not asked for", the component table defaults to ascending.
        sort_dir=pagination.sort_dir or "asc",
        search=search,
        name_eq=name_eq,
    )
    return ComponentDataResponse(**page)


@router.get("/{project_id}/networks/map")
def get_network_map(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    path: NetworkPath,
    carrier: Annotated[str | None, Query()] = None,
) -> MapGeoResponse:
    """One bus carrier's locations and branches, read straight from the record.

    No network is built for this either, and nothing here is cached server-side.
    """
    return MapGeoResponse(**network_map(require_network(auth.model, path), carrier))


@router.get("/{project_id}/networks/map/metrics")
def get_network_map_metrics(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    path: NetworkPath,
    carrier: Annotated[str | None, Query()] = None,
) -> MapMetricsResponse:
    """One bus carrier's capacity statistics, read straight from the record."""
    payload = network_map_metrics(require_network(auth.model, path), carrier)
    return MapMetricsResponse(**payload)


@router.get("/{project_id}/networks/map/frames")
def get_network_map_frames(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    path: NetworkPath,
    carrier: Annotated[str | None, Query()] = None,
    step: Annotated[Step | None, Query()] = None,
    start: Annotated[datetime | None, Query()] = None,
    end: Annotated[datetime | None, Query()] = None,
) -> MapFramesResponse:
    """One bus carrier's time-varying energy balance and flow, per step.

    `start`/`end` window the snapshots, inclusive/exclusive.
    """
    payload = network_map_frames(
        require_network(auth.model, path), carrier, step=step, start=start, end=end
    )
    return MapFramesResponse(**payload)


@router.get("/{project_id}/networks/map/snapshots")
def get_network_map_snapshots(
    auth: Annotated[Authorized[Project], Depends(require_project())], path: NetworkPath
) -> MapSnapshotsResponse:
    """The whole snapshot axis, raw values ascending, plus its horizon."""
    payload = network_map_snapshots(require_network(auth.model, path))
    return MapSnapshotsResponse(**payload)


@router.get("/{project_id}/networks/map/sources")
def get_network_map_sources(
    auth: Annotated[Authorized[Project], Depends(require_project())], path: NetworkPath
) -> MapSourcesResponse:
    """The map source catalog, read straight from the record."""
    payload = network_map_sources(require_network(auth.model, path))
    return MapSourcesResponse(**payload)


@router.get("/{project_id}/networks/map/values")
def get_network_map_values(
    auth: Annotated[Authorized[Project], Depends(require_project())],
    path: NetworkPath,
    component: Annotated[str, Query()],
    source: Annotated[str, Query()],
    step: Annotated[Step | None, Query()] = None,
    start: Annotated[datetime | None, Query()] = None,
    end: Annotated[datetime | None, Query()] = None,
) -> SourceValuesResponse:
    """One source's per-member (and, if time-varying, per-step) data.

    `start`/`end` window the snapshots, inclusive/exclusive.
    """
    payload = network_source_values(
        require_network(auth.model, path),
        component,
        source,
        step=step,
        start=start,
        end=end,
    )
    return SourceValuesResponse(**payload)


@router.get(
    "/{project_id}/networks/export", dependencies=[Depends(rate_limit_expensive)]
)
def export_network(
    auth: Annotated[Authorized[Project], Depends(require_project())], path: NetworkPath
) -> FileResponse:
    """Build the network on demand and hand it back as netCDF.

    Nothing is cached, so a reconverted record is never served stale, and the
    route sits behind the expensive rate limit. Generated into a temp file per
    request and unlinked once the response has streamed; nothing netcdf is
    stored.
    """
    record_dir = require_network(auth.model, path)
    tmp_path = export_netcdf(record_dir)
    try:
        return FileResponse(
            tmp_path,
            media_type="application/x-netcdf",
            background=BackgroundTask(tmp_path.unlink, missing_ok=True),
            # Built by hand rather than through FileResponse's `filename=`,
            # which switches to the RFC 5987 `filename*=` form for names with
            # spaces instead of the plain quoted form.
            headers={
                "Content-Disposition": f'attachment; filename="{export_filename(path)}"'
            },
        )
    except Exception:
        # Once the BackgroundTask above is registered, it owns the cleanup.
        tmp_path.unlink(missing_ok=True)
        raise


@router.delete("/{project_id}/networks")
def delete_project_network(
    auth: Annotated[Authorized[Project], Depends(require_project(ProjectRole.EDITOR))],
    path: NetworkPath,
) -> MessageResponse:
    """Delete an uploaded network's record. A converted or workflow one is 409."""
    name = delete_network(auth.model, path)
    return MessageResponse(message=f"Network {name} deleted successfully")
