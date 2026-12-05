"""Network response schemas"""

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, HttpUrl

from pypsa_app.backend.models import ProjectRole
from recordstats import Step


class DimensionInfo(BaseModel):
    count: int
    start: datetime | None = None
    end: datetime | None = None
    freq: str | None = None


class DimensionsInfo(BaseModel):
    timesteps: DimensionInfo
    periods: DimensionInfo
    scenarios: DimensionInfo


class ColumnAttribute(BaseModel):
    """What the registry knows about one table column."""

    unit: str | None = None
    description: str | None = None
    default: float | str | bool | None = None


class ComponentDataResponse(BaseModel):
    component: str
    description: str | None = None
    attributes: dict[str, ColumnAttribute] = {}
    columns: list[str]
    dtypes: dict[str, str]
    index: list[str]
    data: list[list[Any]]
    total: int
    offset: int
    limit: int


class MapLocations(BaseModel):
    name: list[str]
    bus: list[str]
    x: list[float]
    y: list[float]
    country: list[str | None]
    v_nom: list[float | None]


class MapEdges(BaseModel):
    name: list[str]
    component: list[str]
    carrier: list[str | None]
    loc0: list[str]
    loc1: list[str]
    x0: list[float]
    y0: list[float]
    x1: list[float]
    y1: list[float]
    length: list[float | None]
    geometry: list[list[list[float]] | None]


class MapUnitGroup(BaseModel):
    component: str
    carrier: str
    count: int
    capacity: float | None


class MapConversion(BaseModel):
    name: str
    carrier: str | None
    from_carrier: str
    to_carrier: str


class MapGeoResponse(BaseModel):
    """The map's payload for one bus carrier.

    See `services.map.geo.network_map`.
    """

    carrier: str | None
    carriers: list[str]
    dropped: int
    locations: MapLocations
    edges: MapEdges
    units: dict[str, list[MapUnitGroup]]
    conversions: dict[str, list[MapConversion]]


class MapHorizon(BaseModel):
    start: str
    end: str
    count: int


class MapSteps(BaseModel):
    start: list[str]
    weight: list[float]


CalendarStep = Literal["M", "W", "D"]


class MapSnapshotsResponse(BaseModel):
    """The snapshot axis with its horizon, per-step bucket starts and offered steps."""

    datetime: bool
    horizon: MapHorizon | None
    snapshots: list[str]
    steps: dict[CalendarStep, list[str]]
    offered: list[Step]


type MapTarget = Literal["bus", "branch"]


class SourceEntry(BaseModel):
    """One selectable map source, catalog metadata only, no values."""

    name: str
    label: str | None = None
    description: str | None = None
    ref: str
    kind: Literal["statistic", "attribute"]
    location: Literal["statistic", "static", "input", "output"]
    unit: str | None
    default: float | str | bool | None
    dtype: Literal["numeric", "categorical"]
    signed: bool
    time_varying: bool
    aggregation: Literal["sum", "mean"] | None


class MapSourcesResponse(BaseModel):
    """The whole map source catalog for one network: statistics plus attributes.

    See `services.map.catalog.network_map_sources`.
    """

    statistics: dict[str, list[SourceEntry]]
    attributes: dict[str, list[SourceEntry]]


class SourceValuesResponse(BaseModel):
    """One source's per-member (and, if time-varying, per-step) numbers.

    See `services.map.values.network_source_values`. `values[k][j]` is step `k`,
    member `j`, one row when `steps` is `None`.
    """

    unit: str | None
    signed: bool
    time_varying: bool
    members: list[str]
    component: list[str] | None
    carrier: list[str] | None
    steps: MapSteps | None
    values: list[list[float | None]]


class NetworkEntry(BaseModel):
    """One network in a project's listing.

    `path` is the record path, or the source file's path while the network is
    converting or failed and has no record yet.
    """

    path: str
    state: Literal["ready", "converting", "failed"]
    name: str
    error: str | None = None
    run_id: UUID | None = None
    source_path: str | None = None
    version: str | None = None
    origin: Literal["converted", "upload", "workflow"]


class ProjectNetworkListResponse(BaseModel):
    data: list[NetworkEntry]


class NetworkDetail(NetworkEntry):
    """A ready network's listing entry plus what its record says about itself."""

    rename_note: str | None = None
    dimensions: DimensionsInfo | None = None
    components_count: dict[str, int] | None = None
    meta: dict[str, Any] | None = None
    facets: dict[str, Any] | None = None
    tags: list[str | dict[str, Any]] | None = None
    effective_role: ProjectRole


class NetworkUploadUrlRequest(BaseModel):
    """Add the network file at `url` to the project's `networks/` folder."""

    url: HttpUrl
