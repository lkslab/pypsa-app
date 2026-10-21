"""A chart's default title, derived from its definition."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.charts import ChartDefinition

_SUFFIX = {"duration_curve": "duration curve", "heatmap": "heatmap"}
_LAYERS = {"co2_storage": "CO2 storage sites", "salt_caverns": "Salt caverns"}


def _words(value: str) -> str:
    return value.replace("_", " ")


def default_title(definition: ChartDefinition) -> str:
    """`"Optimal capacity"`, `"Prices duration curve"`: what the chart shows."""
    layer = definition.query.get("layer")
    if definition.source == "resource_map" and layer in _LAYERS:
        return _LAYERS[str(layer)]
    subject = definition.query.get("metric") or definition.query.get("attribute")
    head = _words(str(subject)) if subject else _words(definition.source)
    suffix = _SUFFIX.get(definition.form)
    text = f"{head} {suffix}" if suffix else head
    if definition.facet:
        text = f"{text} by {_words(definition.facet)}"
    return text[:1].upper() + text[1:]
