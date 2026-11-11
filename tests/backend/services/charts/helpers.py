"""Shared chart test helper: a definition in, a payload out, through the real
entry points.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.registry import render_definition
from recordstats import StatisticsFrame, StatisticsQuery

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    import pandas as pd

    from pypsa_app.backend.schemas.charts import ChartPayload


def render_payload(
    source: str,
    query: dict[str, Any],
    records: Sequence[Path],
    network_ids: Sequence[str],
    form: str | None = None,
    facet: str | None = None,
    fold: int | None = None,
    marks: Any = None,
) -> ChartPayload:
    """Validate `(source, form, query)` as a mapping and draw it over `records`."""
    raw: dict[str, Any] = {
        "source": source,
        "query": query,
        "networks": list(network_ids),
    }
    if form is not None:
        raw["form"] = form
    if facet is not None:
        raw["facet"] = facet
    if fold is not None:
        raw["fold"] = fold
    if marks is not None:
        raw["marks"] = marks
    return render_definition(parse_definition(raw), records, network_ids)


def synthetic(
    frame: pd.DataFrame, **query: Any
) -> tuple[StatisticsFrame, StatisticsQuery]:
    """A statistics result over `frame` and the query that would have produced it."""
    dims = tuple(c for c in frame.columns if c != "value")
    metric = query.pop("metric", "installed_capacity")
    return (
        StatisticsFrame(frame=frame, unit="MW", dimensions=dims),
        StatisticsQuery(metric=metric, networks=["n"], **query),
    )
