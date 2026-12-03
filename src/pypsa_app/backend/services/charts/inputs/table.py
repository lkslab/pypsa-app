"""The `table` source: a CSV or NetCDF input file as a cartesian table."""

from __future__ import annotations

from typing import TYPE_CHECKING, Final

import pandas as pd

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.schemas.charts import (
    MAX_SERIES,
    ChartLint,
    ChartPayload,
    Encoding,
    TableChart,
)
from pypsa_app.backend.services.charts.encoding import (
    VALUE,
    check_facet_column,
    table_data,
)
from pypsa_app.backend.services.charts.inputs.kinds import NETCDF
from pypsa_app.backend.services.charts.inputs.readers import (
    apply_filters,
    local_path,
    need,
    open_dataset,
    read_frame,
    reduce_dim,
)
from pypsa_app.backend.services.charts.limits import require_within_row_limit
from pypsa_app.backend.services.charts.lint import table_lint
from pypsa_app.backend.services.charts.titles import default_title

if TYPE_CHECKING:
    from pathlib import Path

    import xarray as xr

    from pypsa_app.backend.schemas.chart_inputs import TableQuery
    from pypsa_app.backend.services.charts.bind import Bound


def _columns(frame: pd.DataFrame) -> str:
    return ", ".join(map(str, frame.columns))


def _netcdf_frame(
    path: Path, query: TableQuery, keep: set[str]
) -> tuple[pd.DataFrame, list[str]]:
    with open_dataset(path) as ds:
        names = [str(v) for v in ds.data_vars]
        variable = query.variable
        if variable is None:
            if len(names) != 1:
                msg = f"set `variable`. Variables: {', '.join(names)}"
                raise UnprocessableError(msg)
            variable = names[0]
        elif variable not in names:
            msg = f"unknown variable {variable!r}. Variables: {', '.join(names)}"
            raise UnprocessableError(msg)
        da: xr.DataArray = ds[variable]
        dims = [str(d) for d in da.dims]
        for dim in query.reduce:
            if dim not in dims or dim in keep:
                msg = (
                    f"unknown dimension {dim!r} to reduce. "
                    f"Dimensions: {', '.join(d for d in dims if d not in keep)}"
                )
                raise UnprocessableError(msg)
        notes: list[str] = []
        for dim in [d for d in dims if d not in keep]:
            how = query.reduce.get(dim)
            if how is None:
                notes.append(f"{dim}: first of {da.sizes[dim]}")
                how = "first"
            da = reduce_dim(da, dim, how)
        da = da.load()
    frame = da.to_series().reset_index() if da.ndim else da.to_frame().reset_index()
    return frame.rename(columns={da.name or variable: variable}), notes


def _value_column(frame: pd.DataFrame, query: TableQuery, used: set[str]) -> str:
    if query.value is not None:
        need(frame, query.value)
        return query.value
    numeric = [
        str(c)
        for c in frame.columns
        if c not in used and pd.api.types.is_numeric_dtype(frame[c])
    ]
    if len(numeric) != 1:
        msg = (
            "set `value`: the numeric columns outside x, series and facet are "
            f"{', '.join(numeric) or 'none'}. Columns: {_columns(frame)}"
        )
        raise UnprocessableError(msg)
    return numeric[0]


def _is_time(values: pd.Series) -> bool:
    if values.empty:
        return False
    if pd.api.types.is_datetime64_any_dtype(values):
        return bool(values.notna().all())
    if not pd.api.types.is_string_dtype(values) and values.dtype != object:
        return False
    if not values.map(lambda v: isinstance(v, str)).all():
        return False
    try:
        pd.to_datetime(values, format="ISO8601")
    except (ValueError, TypeError):
        return False
    return True


class TableSource:
    """A file's table columns as bars, lines, areas or a heatmap."""

    name: Final = "table"
    binds: Final = "files"

    def render(self, definition: TableChart, bound: Bound) -> ChartPayload:
        """Read, reduce, filter and aggregate the bound file into a table."""
        query, facet = definition.query, definition.facet
        if definition.form == "heatmap" and query.series is None:
            msg = "a heatmap needs a series: name the column on its rows"
            raise UnprocessableError(msg)
        path = local_path(bound.locals, definition.files[0])
        if query.variable is not None and path.suffix.lower() not in NETCDF:
            msg = "`variable` names a NetCDF variable; a CSV plots its `value` column"
            raise UnprocessableError(msg)
        notes: list[str] = []
        keys = [k for k in (query.x, query.series, facet) if k is not None]
        if path.suffix.lower() in NETCDF:
            frame, notes = _netcdf_frame(path, query, set(keys))
        else:
            frame = read_frame(path)
        need(frame, *keys)
        frame = apply_filters(frame, query.filters)
        if frame.empty:
            msg = f"no rows of {path.name} remain after filtering"
            raise UnprocessableError(msg)
        value = _value_column(frame, query, set(keys))
        if not pd.api.types.is_numeric_dtype(
            frame[value]
        ) or pd.api.types.is_bool_dtype(frame[value]):
            msg = f"value column {value!r} is not numeric"
            raise UnprocessableError(msg)
        keys = list(dict.fromkeys(keys))
        grouped = (
            frame.groupby(keys, sort=False, dropna=False)[value]
            .agg(query.aggregate)
            .reset_index()
            .rename(columns={value: VALUE})
        )
        require_within_row_limit(len(grouped))
        if query.series is not None:
            count = grouped[query.series].nunique()
            if count > MAX_SERIES:
                msg = (
                    f"{count} series on {query.series!r} exceed the {MAX_SERIES} a "
                    f"chart draws; filter {query.series} to fewer values"
                )
                raise UnprocessableError(msg)
        enc = Encoding(
            x=query.x,
            series=query.series,
            time=_is_time(grouped[query.x]),
            facet=facet,
        )
        return ChartPayload(
            data=table_data(grouped, enc),
            unit=query.unit,
            title=query.title or value,
            notes=notes,
        )

    def title(self, definition: TableChart) -> str:
        """The generic subject and form title."""
        return default_title(definition)

    def lint(self, definition: TableChart, payload: ChartPayload) -> ChartLint:
        """What the payload draws, counted as its kind."""
        return table_lint(payload, definition.facet)

    def check(self, definition: TableChart) -> None:
        """Refuse a facet that is no dimension to split by."""
        check_facet_column(definition.facet)


SOURCE = TableSource()
