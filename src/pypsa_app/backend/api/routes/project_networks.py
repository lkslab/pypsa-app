"""A project's networks: the listing, and every read keyed by record path.

Each route takes the record's project-relative `path` as a query parameter, so
a path with slashes needs no encoding into the URL.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.api.deps import (
    Authorized,
    NetworkPath,
    RecordDir,
    ScratchDir,
    get_db,
    require_project,
)
from pypsa_app.backend.api.ratelimit import rate_limit_expensive
from pypsa_app.backend.api.streaming import iter_upload_file
from pypsa_app.backend.models import Project
from pypsa_app.backend.schemas.catalogue import NetworkCatalogue
from pypsa_app.backend.schemas.common import MessageResponse, PaginationParams
from pypsa_app.backend.schemas.network import (
    ComponentDataResponse,
    MapGeoResponse,
    MapSnapshotsResponse,
    MapSourcesResponse,
    MapTarget,
    NetworkDetail,
    NetworkEntry,
    NetworkUploadUrlRequest,
    ProjectNetworkListResponse,
    SourceValuesResponse,
)
from pypsa_app.backend.services.charts.profile import network_catalogue
from pypsa_app.backend.services.map.catalog import network_map_sources
from pypsa_app.backend.services.map.geo import network_map
from pypsa_app.backend.services.map.snapshots import network_map_snapshots
from pypsa_app.backend.services.map.values import network_source_values
from pypsa_app.backend.services.networks.export import export_response
from pypsa_app.backend.services.networks.ingest import (
    stage_upload_file,
    stage_upload_url,
)
from pypsa_app.backend.services.networks.records import (
    delete_network,
    network_detail,
)
from pypsa_app.backend.services.networks.scan import list_networks
from pypsa_app.backend.services.networks.tables import component_page
from recordstats import Step

router = APIRouter()


@router.get("/{project_id}/networks")
def list_project_networks(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
) -> ProjectNetworkListResponse:
    """List the project's networks, converting any new or changed network file."""
    return list_networks(db, auth.model)


@router.post("/{project_id}/networks/upload", status_code=202)
async def upload_network(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
    file: UploadFile,
) -> NetworkEntry:
    """Accept a network file (`.nc`, `.h5`, `.xlsx`) and stage it for conversion."""
    return await run_in_threadpool(
        stage_upload_file,
        db,
        auth.access,
        file.filename or "",
        iter_upload_file(file),
    )


@router.post("/{project_id}/networks/upload-url", status_code=202)
async def upload_network_from_url(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
    body: NetworkUploadUrlRequest,
) -> NetworkEntry:
    """Stage a network file URL for download and conversion."""
    return await run_in_threadpool(stage_upload_url, db, auth.access, str(body.url))


@router.get("/{project_id}/networks/detail")
def get_project_network(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    path: NetworkPath,
    db: Annotated[Session, Depends(get_db)],
) -> NetworkDetail:
    """One network's entry with the headline facts its record carries."""
    return network_detail(db, auth.access, path)


@router.get("/{project_id}/networks/components/{component_name}")
def get_component_data(
    component_name: str,
    record: RecordDir,
    pagination: Annotated[PaginationParams, Depends()],
    search: Annotated[str | None, Query()] = None,
    name_eq: Annotated[str | None, Query()] = None,
) -> ComponentDataResponse:
    """One page of a component's static table, read straight from the record.

    No network is built for this. The record answers the page out of parquet.
    """
    return component_page(
        record,
        component_name,
        offset=pagination.offset,
        limit=pagination.limit,
        sort_by=pagination.sort_by,
        # None means "not asked for", the component table defaults to ascending.
        sort_dir=pagination.sort_dir or "asc",
        search=search,
        name_eq=name_eq,
    )


@router.get("/{project_id}/networks/map")  # noqa: FAST003
def get_network_map(
    record: RecordDir,
    carrier: Annotated[str | None, Query()] = None,
) -> MapGeoResponse:
    """One bus carrier's locations and branches, read straight from the record.

    No network is built for this either, and nothing here is cached server-side.
    """
    return network_map(record, carrier)


@router.get("/{project_id}/networks/catalogue")  # noqa: FAST003
def get_network_catalogue(record: RecordDir, path: NetworkPath) -> NetworkCatalogue:
    """The record's profile and the charts it can draw, each a definition or a skip."""
    return network_catalogue(record, path)


@router.get("/{project_id}/networks/map/snapshots")  # noqa: FAST003
def get_network_map_snapshots(record: RecordDir) -> MapSnapshotsResponse:
    """The whole snapshot axis, raw values ascending, plus its horizon."""
    return network_map_snapshots(record)


@router.get("/{project_id}/networks/map/sources")  # noqa: FAST003
def get_network_map_sources(
    record: RecordDir,
    carrier: Annotated[str | None, Query()] = None,
) -> MapSourcesResponse:
    """The map source catalog for one bus carrier, read straight from the record."""
    return network_map_sources(record, carrier)


@router.get("/{project_id}/networks/map/values")  # noqa: FAST003
def get_network_map_values(
    record: RecordDir,
    target: Annotated[MapTarget, Query()],
    source: Annotated[str, Query()],
    carrier: Annotated[str | None, Query()] = None,
    step: Annotated[Step | None, Query()] = None,
    start: Annotated[datetime | None, Query()] = None,
    end: Annotated[datetime | None, Query()] = None,
) -> SourceValuesResponse:
    """One source's per-member (and, if time-varying, per-step) numbers.

    `source` is a catalog entry's `ref`. `start`/`end` window the snapshots,
    inclusive/exclusive.
    """
    return network_source_values(
        record,
        carrier,
        target,
        source,
        step=step,
        start=start,
        end=end,
    )


@router.get(
    "/{project_id}/networks/export",  # noqa: FAST003
    dependencies=[Depends(rate_limit_expensive)],
)
def export_network(
    record: RecordDir, path: NetworkPath, scratch_dir: ScratchDir
) -> FileResponse:
    """Build the network on demand and hand it back as netCDF.

    Nothing is cached, so a reconverted record is never served stale, and the
    route sits behind the expensive rate limit. Generated into a temp file per
    request and unlinked once the response has streamed; nothing netcdf is
    stored.
    """
    return export_response(record, path, scratch_dir=scratch_dir)


@router.delete("/{project_id}/networks")
def delete_project_network(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    path: NetworkPath,
) -> MessageResponse:
    """Delete an uploaded network's record. A converted or workflow one is 409."""
    return delete_network(auth.access, path)
