"""Paged reads of a component's static table, for the network component route."""

from __future__ import annotations

import operator
from functools import reduce
from typing import TYPE_CHECKING, Any, Literal, TypedDict, cast

import narwhals as nw

from pypsa_app.backend.utils.serializers import is_nonfinite_float
from recordstats.record import BOOKKEEPING_COLUMNS, NAME_COLUMN
from recordstats.views import RecordSQL, record_sql

if TYPE_CHECKING:
    from pathlib import Path

    from duckdb import DuckDBPyRelation


class ComponentPage(TypedDict):
    """One page of a component's static table, as ComponentDataResponse expects."""

    component: str
    columns: list[str]
    dtypes: dict[str, str]
    index: list[str]
    data: list[list[Any]]
    total: int
    offset: int
    limit: int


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
) -> ComponentPage:
    """One page of `component`'s static table, read out of the record at `record_path`.

    Filtering, sorting and the slice are all pushed into the frame, so the only
    rows that leave the parquet files are the page itself plus the count behind
    `total`. A component table never loads the network.

    Static means non-varying, an attribute that varies over a snapshot lives in
    the record's long frames and is no column here.

    Raises `ComponentNotFoundError` for a component type the record does not hold.
    """
    with record_sql(record_path) as sql:
        return _component_page(
            sql,
            component,
            offset=offset,
            limit=limit,
            sort_by=sort_by,
            sort_dir=sort_dir,
            search=search,
            name_eq=name_eq,
        )


def _component_page(  # noqa: PLR0913
    sql: RecordSQL,
    component: str,
    *,
    offset: int,
    limit: int,
    sort_by: str | None,
    sort_dir: Literal["asc", "desc"],
    search: str | None,
    name_eq: str | None,
) -> ComponentPage:
    frame = nw.from_native(sql.con.table(sql.static(component)))
    schema = frame.collect_schema()
    columns = [
        name
        for name in schema.names()
        if name != NAME_COLUMN and name not in BOOKKEEPING_COLUMNS
    ]
    frame = frame.select(NAME_COLUMN, *columns)

    if name_eq is not None:
        frame = frame.filter(nw.col(NAME_COLUMN) == name_eq)
    if search:
        frame = frame.filter(_search_expr([NAME_COLUMN, *columns], search))

    total = int(frame.select(nw.len()).collect().rows()[0][0])

    if sort_by and (sort_by == NAME_COLUMN or sort_by in columns):
        frame = frame.sort(sort_by, descending=sort_dir == "desc")

    rows = _sliced(frame, offset, limit).collect().rows()
    return {
        "component": component,
        "columns": columns,
        "dtypes": {name: _dtype_name(schema[name]) for name in columns},
        "index": [str(row[0]) for row in rows],
        "data": [
            [None if is_nonfinite_float(value) else value for value in row[1:]]
            for row in rows
        ],
        "total": total,
        "offset": offset,
        "limit": limit,
    }


def _search_expr(columns: list[str], search: str) -> nw.Expr:
    """Case-insensitive substring match on any of `columns`, read as text.

    Non-regex, so a user typing `[` searches for a bracket. A null column reads
    as no match rather than as a null that would drop the row.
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


def _sliced(frame: nw.LazyFrame[Any], offset: int, limit: int) -> nw.LazyFrame[Any]:
    """`frame` narrowed to the `offset`/`limit` window, still unexecuted.

    narwhals' lazy API has `head` but no offset, and taking `offset + limit`
    rows to throw the first `offset` away reads the whole table on a deep page.
    Every frame a record hands over is DuckDB-backed, so its own LIMIT is there.
    """
    relation = cast("DuckDBPyRelation", frame.to_native())
    return cast(
        "nw.LazyFrame[Any]", nw.from_native(relation.limit(limit, offset=offset))
    )


def _dtype_name(dtype: object) -> str:
    """A frame dtype as the pandas-style string the table client reads.

    Parameterised dtypes (`Datetime(time_unit='us', ...)`) drop their parameters.
    """
    base = str(dtype).split("(")[0]
    return _DTYPE_NAMES.get(base, base.lower())
