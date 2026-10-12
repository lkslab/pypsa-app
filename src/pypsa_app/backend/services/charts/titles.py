"""A chart's default title, derived from its recipe call."""

from __future__ import annotations

from typing import Any

_SUFFIX = {"duration_curve": "duration curve", "heatmap": "heatmap"}


def _words(value: str) -> str:
    return value.replace("_", " ")


def default_title(recipe: str, params: dict[str, Any]) -> str:
    """`"Optimal capacity"`, `"Prices duration curve"`: what the chart shows."""
    subject = params.get("metric") or params.get("attribute")
    head = _words(str(subject)) if subject else _words(recipe)
    suffix = _SUFFIX.get(recipe)
    text = f"{head} {suffix}" if suffix else head
    return text[:1].upper() + text[1:]
