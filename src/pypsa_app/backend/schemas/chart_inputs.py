"""Schemas of the file-bound chart sources: the queries over a run's input
files and the grid and geometry payloads they draw.
"""

from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = [
    "Bbox",
    "CoordRange",
    "CsvColumn",
    "CsvDescription",
    "FileDescription",
    "FileWindow",
    "GeometryData",
    "GeometryQuery",
    "GridData",
    "GridQuery",
    "InputChrome",
    "Join",
    "NetcdfDescription",
    "NetcdfVariable",
    "Reduction",
    "TableQuery",
    "VectorDescription",
    "Window",
]

Bbox = tuple[float, float, float, float]  # west, south, east, north
# An int is a position, any other str a label, and the literals name the reductions.
Reduction = Literal["mean", "sum", "first"] | int | str  # noqa: PYI051
Aggregate = Literal["sum", "mean", "first"]
Filters = dict[str, str | float | list[str | float]]
Bands = Annotated[int, Field(ge=2, le=12)] | list[float]


class FileWindow(BaseModel):
    """A project-relative geometry file framing the figure, optionally the
    features whose `property` is in `values`.
    """

    model_config = ConfigDict(extra="forbid")

    file: str = Field(min_length=1, description="A project-relative geometry file.")
    property: str | None = Field(
        default=None, description="The feature property `values` filters on."
    )
    values: list[str] | None = Field(
        default=None, description="Keep the features whose property is one of these."
    )

    @model_validator(mode="after")
    def _both_or_neither(self) -> Self:
        if (self.property is None) != (self.values is None):
            msg = "window needs both `property` and `values`, or neither"
            raise ValueError(msg)
        return self


Window = Bbox | FileWindow


class Join(BaseModel):
    """A table joined onto the geometry's features by a property."""

    model_config = ConfigDict(extra="forbid")

    file: str = Field(min_length=1, description="The second file of the chart.")
    on: str = Field(description="The feature property to join on.")
    value: str = Field(description="The column that becomes the bound value.")
    key: str | None = Field(
        default=None, description="The table column matched to `on`; defaults to `on`."
    )
    filters: Filters = Field(
        default_factory=dict, description="Keep the rows whose column equals a value."
    )
    aggregate: Aggregate = Field(
        default="sum", description="How rows sharing a key combine."
    )


class InputChrome(BaseModel):
    """The labels every file-bound query may override."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(default=None, description="Replaces the default title.")
    unit: str | None = Field(default=None, description="Replaces the file's unit.")
    credit: str | None = Field(default=None, description="The data's attribution.")


class GridQuery(InputChrome):
    """A gridded variable of a NetCDF file, drawn as cells."""

    variable: str | None = Field(
        default=None,
        min_length=1,
        description="The variable to draw. Defaults to the only one with x and y.",
    )
    x: str | None = Field(
        default=None,
        min_length=1,
        description="The dimension on x. Defaults to x, lon or longitude.",
    )
    y: str | None = Field(
        default=None,
        min_length=1,
        description="The dimension on y. Defaults to y, lat or latitude.",
    )
    reduce: dict[str, Reduction] = Field(
        default_factory=dict,
        description="Per remaining dimension: mean, sum, first, a position or a label.",
    )
    window: Window | None = Field(
        default=None, description="A bbox [west, south, east, north] or a file."
    )
    bands: Bands | None = Field(
        default=None, description="A band count (2-12) or explicit edges."
    )
    range: tuple[float, float] | None = Field(
        default=None, description="Pin the colour scale to [min, max]."
    )


class GeometryQuery(InputChrome):
    """Features of a vector file, drawn as polygons, points or lines."""

    value: str | None = Field(default=None, description="The property to colour by.")
    category: str | None = Field(
        default=None, description="The property that splits points into series."
    )
    filters: Filters = Field(
        default_factory=dict, description="Keep the features whose property matches."
    )
    lon: str | None = Field(default=None, description="The CSV longitude column.")
    lat: str | None = Field(default=None, description="The CSV latitude column.")
    wkt: str | None = Field(default=None, description="The CSV WKT geometry column.")
    join: Join | None = Field(default=None, description="A table joined on.")
    window: Window | None = Field(
        default=None, description="A bbox [west, south, east, north] or a file."
    )
    bands: Bands | None = Field(
        default=None, description="A band count (2-12) or explicit edges."
    )
    range: tuple[float, float] | None = Field(
        default=None, description="Pin the colour scale to [min, max]."
    )


class TableQuery(InputChrome):
    """A table of a CSV or NetCDF file."""

    variable: str | None = Field(
        default=None,
        min_length=1,
        description="The NetCDF variable; optional when the file has only one.",
    )
    reduce: dict[str, Reduction] = Field(
        default_factory=dict,
        description="Per remaining NetCDF dimension: mean, sum, first, a position "
        "or a label.",
    )
    x: str = Field(min_length=1, description="The column on x.")
    series: str | None = Field(default=None, description="The column splitting series.")
    value: str | None = Field(default=None, description="The column to plot.")
    filters: Filters = Field(
        default_factory=dict, description="Keep the rows whose column equals a value."
    )
    aggregate: Aggregate = Field(
        default="sum", description="How rows sharing x and series combine."
    )


class GridData(BaseModel):
    """Cell values on a regular grid, rows y ascending: `values[j][i]` is the
    cell at `y[j]`, `x[i]`.
    """

    kind: Literal["grid"] = "grid"
    x: list[float]
    y: list[float]
    values: list[list[float | None]]
    name: str
    factor: int
    bbox: Bbox
    context: list[dict[str, Any]] | None = None


class GeometryData(BaseModel):
    """GeoJSON features in lon/lat with their properties."""

    kind: Literal["geometry"] = "geometry"
    geometry: Literal["polygon", "point", "line"]
    features: list[dict[str, Any]]
    value: str | None = None
    category: str | None = None
    name: str
    key: str
    simplified: float | None = None
    bbox: Bbox
    context: list[dict[str, Any]] | None = None


class NetcdfVariable(BaseModel):
    """One data variable of a NetCDF file."""

    name: str
    dims: list[str]
    shape: list[int]
    long_name: str | None = None
    units: str | None = None


class CoordRange(BaseModel):
    """A coordinate's size and its extent."""

    size: int
    min: float | str | None = None
    max: float | str | None = None


class NetcdfDescription(BaseModel):
    """What a NetCDF file holds: its variables, coordinates and attributes."""

    kind: Literal["netcdf"] = "netcdf"
    variables: list[NetcdfVariable]
    coords: dict[str, CoordRange]
    attrs: dict[str, str]


class VectorDescription(BaseModel):
    """What a vector file holds: its geometry types, properties and extent."""

    kind: Literal["geojson"] = "geojson"
    geometry_types: list[str]
    features: int
    properties: list[str]
    bbox: Bbox | None
    crs: str


class CsvColumn(BaseModel):
    """A CSV column and its dtype."""

    name: str
    dtype: str


class CsvDescription(BaseModel):
    """What a CSV file holds: its columns, row count and first rows."""

    kind: Literal["csv"] = "csv"
    columns: list[CsvColumn]
    rows: int
    sample: list[dict[str, Any]]


FileDescription = Annotated[
    NetcdfDescription | VectorDescription | CsvDescription,
    Field(discriminator="kind"),
]
