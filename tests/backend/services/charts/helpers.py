"""Shared chart test helper: a definition in, a payload out, through the real
entry points.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pandas as pd

from pypsa_app.backend.services.charts.bind import Bound
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.registry import render_definition
from pypsa_app.backend.workdir.record import write_network_record
from recordstats import StatisticsFrame, StatisticsQuery
from tests.recordstats.networks import timed_network

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

    from pypsa_app.backend.schemas.charts import ChartPayload
    from pypsa_app.backend.services.charts.source import Binds


def bound_over(binds: Binds, locals: Mapping[str, Path]) -> Bound:  # noqa: A002
    """A `Bound` over `locals`: paths from the keys, version empty."""
    return Bound(binds, tuple(locals), "", dict(locals))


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
    return render_definition(
        parse_definition(raw),
        bound_over("records", dict(zip(network_ids, records, strict=True))),
    )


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


def sankey_unit_record(
    path: Path, other_unit: str, other_carrier: str = "AC", *, with_load: bool = False
) -> Path:
    """Two buses with known dispatch and different units for Sankey tests."""
    n = timed_network()
    n.add("Bus", "a", carrier="AC", unit="MWh")
    n.add("Bus", "b", carrier=other_carrier, unit=other_unit)
    n.add("Generator", "gena", bus="a", carrier="wind")
    n.add("Generator", "genb", bus="b", carrier="wind")
    n.generators_t.p = pd.DataFrame(
        {"gena": [1.0, 1.0], "genb": [0.5, 0.5]}, index=n.snapshots
    )
    if with_load:
        n.add("Load", "load", bus="a", carrier="wind")
        n.loads_t.p = pd.DataFrame({"load": [0.5, 0.5]}, index=n.snapshots)
    write_network_record(n, path)
    return path
