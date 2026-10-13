"""A statistics query as a JSON-ready table, shared by the route and the agent.

`statistics_table` runs the engine over the resolved records and turns its
frame into plain columns: timestamps (snapshots, steps) become ISO strings, and
NaN or infinite values become `None`, since JSON cannot carry them. Both HTTP
surfaces go through here, so the table is the same wherever it is asked for.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING
from uuid import UUID  # noqa: TC003 - pydantic resolves it at runtime

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from pypsa_app.backend.errors import DomainError
from recordstats.engine import compute_statistics
from recordstats.query import StatisticsQuery
from recordstats.vocabulary import MAX_NETWORKS, StatisticsParams

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

Cell = str | float | int | None

# The rows a result may have before the caller is told to narrow the query.
MAX_ROWS = 100_000


class StatisticsResultTooLargeError(DomainError):
    """The statistic has more rows than the caller may be sent."""

    status_code = 422

    def __init__(self, rows: int, max_rows: int) -> None:
        super().__init__(
            f"the result has {rows} rows, above the {max_rows} limit; "
            "group or filter it further"
        )


class StatisticsRequest(BaseModel):
    """What the public route takes: the `query` a statistics chart carries, over
    `networks`, record paths inside the workdir of `project_id`."""

    model_config = ConfigDict(extra="forbid")

    project_id: UUID
    networks: list[str] = Field(min_length=1, max_length=MAX_NETWORKS)
    query: StatisticsParams


def statistics_query(networks: list[str], params: StatisticsParams) -> StatisticsQuery:
    """The engine's `StatisticsQuery`: `params` as the caller set them over `networks`.

    The metric-specific refusals (an option the metric does not take) raise here
    as `StatisticsQueryError`, which the app maps to 422.
    """
    return StatisticsQuery(networks=networks, **params.model_dump(exclude_unset=True))


@dataclass(frozen=True)
class StatisticsTable:
    """A statistic as columns of equal length, `dimensions` then `value`."""

    metric: str
    unit: str | None
    dimensions: list[str]
    columns: dict[str, list[Cell]]
    total_rows: int


def statistics_table(
    query: StatisticsQuery,
    records: Sequence[Path],
    *,
    head: int | None = None,
) -> StatisticsTable:
    """`query` over the `records`, aligned with `query.networks`, as a table.

    Raises `StatisticsResultTooLargeError` before any cell is converted when
    the frame has more than `MAX_ROWS` rows. `head` keeps only the first rows
    of the columns, `total_rows` still counting all of them.
    """
    result = compute_statistics(query, records)
    frame = result.frame
    total = len(frame)
    if total > MAX_ROWS:
        raise StatisticsResultTooLargeError(total, MAX_ROWS)
    if head is not None:
        frame = frame.head(head)
    return StatisticsTable(
        metric=query.metric,
        unit=result.unit,
        dimensions=list(result.dimensions),
        columns={str(name): _cells(frame[name]) for name in frame.columns},
        total_rows=total,
    )


def _cells(column: pd.Series) -> list[Cell]:
    return [_cell(value) for value in column.tolist()]


def _cell(value: object) -> Cell:
    """One JSON-safe cell: missing and non-finite values are `None`."""
    if value is None or value is pd.NaT or value is pd.NA:
        return None
    if isinstance(value, datetime):  # pd.Timestamp included
        return value.isoformat()
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (str, int)):
        return value
    return str(value)
