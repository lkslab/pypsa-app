"""Shared chart test helper: a request in, a spec out, through the real entry points."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.registry import render_definition

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

    from pypsa_app.backend.services.charts.spec import ChartSpec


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
