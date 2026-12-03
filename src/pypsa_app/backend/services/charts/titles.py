"""A chart's default title, derived from its definition."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.charts import ChartDefinition

_SUFFIX = {
    "duration_curve": "duration curve",
    "heatmap": "heatmap",
    "delta": "change",
}


def _words(value: str) -> str:
    return value.replace("_", " ")


def default_title(definition: ChartDefinition, *, suffix: str | None = None) -> str:
    """The subject, the form's suffix and the facet, `suffix` replacing the form's."""
    query = definition.query
    subject = (
        getattr(query, "metric", None)
        or getattr(query, "attribute", None)
        or getattr(query, "carrier", None)
        or getattr(query, "variable", None)
        or getattr(query, "value", None)
    )
    head = _words(str(subject)) if subject else _words(definition.source)
    suffix = suffix or _SUFFIX.get(definition.form)
    text = f"{head} {suffix}" if suffix else head
    facet = getattr(definition, "facet", None)
    if facet:
        text = f"{text} by {_words(facet)}"
    return text[:1].upper() + text[1:]
