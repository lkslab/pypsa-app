"""Paged reads of a component's static table, for the network component route."""

from __future__ import annotations

import operator
from functools import reduce
from typing import TYPE_CHECKING, Literal

import narwhals as nw

from pypsa_app.backend.schemas.network import ColumnAttribute, ComponentDataResponse
from pypsa_app.backend.utils.serializers import clean_float, is_nonfinite_float
from recordstats import open_record, sliced

if TYPE_CHECKING:
    from pathlib import Path

    from recordstats import RecordReader


# The table client switches on `bool` and on an `int`/`float` prefix, so the
# dtype strings stay pandas' spelling rather than narwhals'.
_DTYPE_NAMES = {
    "Boolean": "bool",
    "String": "object",
    "Categorical": "object",
    "Enum": "object",
    "Date": "datetime64[ns]",
    "Datetime": "datetime64[ns]",
    "Duration": "timedelta64[ns]",
}


def component_page(  # noqa: PLR0913
    record_path: Path,
    component: str,
    *,
    offset: int,
    limit: int,
    sort_by: str | None = None,
    sort_dir: Literal["asc", "desc"] = "asc",
    search: str | None = None,
    name_eq: str | None = None,
) -> ComponentDataResponse:
    """One page of `component`'s static table, read out of the record at `record_path`.

    Filtering, sorting and the slice run in the frame, never on a loaded network.
    Static means non-varying, so time-varying attributes are no column here.

    Raises `ComponentNotFoundError` for a component type the record does not hold.
    """
    with open_record(record_path) as reader:
        return _component_page(
            reader,
            component,
            offset=offset,
            limit=limit,
            sort_by=sort_by,
            sort_dir=sort_dir,
            search=search,
            name_eq=name_eq,
        )


def _component_page(  # noqa: PLR0913
    reader: RecordReader,
    component: str,
    *,
    offset: int,
    limit: int,
    sort_by: str | None,
    sort_dir: Literal["asc", "desc"],
    search: str | None,
    name_eq: str | None,
) -> ComponentDataResponse:
    frame = reader.relation(component)
    schema = frame.collect_schema()
    columns = schema.names()[1:]

    if name_eq is not None:
        frame = frame.filter(nw.col("name") == name_eq)
    if search:
        frame = frame.filter(_search_expr(["name", *columns], search))

    total = int(frame.select(nw.len()).collect().rows()[0][0])

    if sort_by and (sort_by == "name" or sort_by in columns):
        frame = frame.sort(sort_by, descending=sort_dir == "desc")

    rows = sliced(frame, offset=offset, limit=limit).collect().rows()
    return ComponentDataResponse(
        component=component,
        description=reader.component_description(component),
        attributes=_column_attributes(reader, component, columns),
        columns=columns,
        dtypes={name: _dtype_name(schema[name]) for name in columns},
        index=[str(row[0]) for row in rows],
        data=[
            [None if is_nonfinite_float(value) else value for value in row[1:]]
            for row in rows
        ],
        total=total,
        offset=offset,
        limit=limit,
    )


def _column_attributes(
    reader: RecordReader, component: str, columns: list[str]
) -> dict[str, ColumnAttribute]:
    """Registry facts for the columns that have any, the rest left out."""
    specs = reader.attribute_specs(component)
    outputs = reader.output_specs(component)
    found: dict[str, ColumnAttribute] = {}
    for column in columns:
        if column in specs:
            spec = specs[column]
            default = spec["default"]
            if isinstance(default, int | float) and not isinstance(default, bool):
                default = clean_float(default)
            found[column] = ColumnAttribute(
                unit=spec["unit"], description=spec["description"], default=default
            )
        elif column in outputs and outputs[column]["unit"]:
            found[column] = ColumnAttribute(unit=outputs[column]["unit"])
    return found


def _search_expr(columns: list[str], search: str) -> nw.Expr:
    """Case-insensitive substring match on any of `columns`, read as text.

    Non-regex, so `[` searches for a bracket. A null column is no match.
    """
    needle = search.lower()
    return reduce(
        operator.or_,
        (
            nw.col(name)
            .cast(nw.String)
            .str.to_lowercase()
            .str.contains(needle, literal=True)
            .fill_null(value=False)
            for name in columns
        ),
    )


def _dtype_name(dtype: object) -> str:
    """A frame dtype as the pandas-style string the table client reads.

    Parameterised dtypes (`Datetime(time_unit='us', ...)`) drop their parameters.
    """
    base = str(dtype).split("(")[0]
    return _DTYPE_NAMES.get(base, base.lower())
