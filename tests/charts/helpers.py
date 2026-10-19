"""Shared chart test helpers: a request in, a spec out, via the real entry points."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.registry import render_definition
from recordstats.errors import ComponentNotFoundError
from recordstats.views import has_results, record_meta, record_sql

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pypsa_app.backend.services.charts.spec import ChartSpec


def interim_profile(path: Path) -> dict[str, Any]:
    """The sweep doc's `profile`, read from recordstats under the `RecordProfile`
    key names.

    Replaced by `record_profile(path).model_dump(mode="json")` when package A
    lands; until then `snapshot_step` stays `None` and `sectors` empty.
    """
    meta = record_meta(path)
    bus_count = 0
    countries: list[str] = []
    bus_carriers: list[str] = []
    with record_sql(path) as sql:
        snapshot_count = sql.snapshot_count
        try:
            view = sql.static("Bus")
        except ComponentNotFoundError:
            view = None
        if view is not None:
            columns = sql.static_columns("Bus")
            bus_count = int(sql.query(f"SELECT count(*) AS n FROM {view}")["n"][0])
            if "country" in columns:
                countries = _distinct(sql, view, "country")
            if "carrier" in columns:
                bus_carriers = _distinct(sql, view, "carrier")
    return {
        "solved": has_results(path),
        "multi_period": meta.multi_period,
        "periods": [p.period for p in meta.periods],
        "scenarios": [s.scenario for s in meta.scenarios],
        "snapshot_count": snapshot_count,
        "snapshot_step": None,
        "bus_count": bus_count,
        "countries": countries,
        "bus_carriers": [{"name": name} for name in bus_carriers],
        "sectors": [],
    }


def _distinct(sql: Any, view: str, column: str) -> list[str]:
    rows = sql.query(f"SELECT DISTINCT {column} AS v FROM {view} ORDER BY v")
    return [str(v) for v in rows["v"] if isinstance(v, str) and v]


def render_spec(
    source: str,
    query: dict[str, Any],
    records: Sequence[Path],
    network_ids: Sequence[str],
    form: str | None = None,
    facet: str | None = None,
) -> ChartSpec:
    """Validate `(source, form, query)` and draw it over `records`."""
    definition = parse_definition(source, form, query, list(network_ids), facet)
    return render_definition(definition, records, network_ids)
