"""The inline `::chart{...}` report directive: write and parse.

A directive carries the whole definition (`source`, `form`, `networks`,
`query`, `facet`), so a report needs no stored chart. `networks` and `query` are compact
JSON, quoted so a path holding `}`, `,` or a quote survives the round trip. An
input source's directive names no `networks`: its files are the query's run.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pypsa_app.backend.services.charts.definition import FORMS, needs_networks

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pypsa_app.backend.schemas.charts import ChartDefinition

__all__ = [
    "ParsedChart",
    "chart_directive",
    "directive_networks",
    "parse_chart_directives",
]

_FRAME_ATTRS = ("title", "subtitle", "caption", "credit", "width")

_LINE_RE = re.compile(r"^::chart\{(.*)\}\s*$", re.MULTILINE)
_ATTR_RE = re.compile(
    r"""([A-Za-z_][\w-]*)=(?:"((?:\\.|[^"\\])*)"|'((?:\\.|[^'\\])*)'|(\S*))"""
)
_UNESCAPE_RE = re.compile(r"\\(.)")


def _quote(value: str) -> str:
    """Single quotes when the value holds a `"`, double quotes otherwise."""
    quote = "'" if '"' in value else '"'
    escaped = value.replace("\\", "\\\\").replace("\n", "\\n")
    escaped = escaped.replace(quote, "\\" + quote)
    return f"{quote}{escaped}{quote}"


def _unescape(raw: str) -> str:
    return _UNESCAPE_RE.sub(lambda m: "\n" if m.group(1) == "n" else m.group(1), raw)


def _json(value: object) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def chart_directive(
    definition: ChartDefinition, frame: Mapping[str, str] | None = None
) -> str:
    """The canonical directive line that draws `definition` in a report."""
    attrs: list[tuple[str, str]] = [("source", definition.source)]
    if len(FORMS[definition.source]) > 1:
        attrs.append(("form", definition.form))
    if needs_networks(definition.source, definition.form):
        attrs.append(("networks", _json(definition.networks)))
    if definition.query:
        attrs.append(("query", _json(definition.query)))
    if definition.facet:
        attrs.append(("facet", definition.facet))
    for name in _FRAME_ATTRS:
        value = (frame or {}).get(name)
        # an explicit "" is written: the report then shows no such field
        # where it would otherwise fall back to the chart's own title
        if value is not None:
            attrs.append((name, value))
    return "::chart{" + " ".join(f"{k}={_quote(v)}" for k, v in attrs) + "}"


@dataclass(frozen=True)
class ParsedChart:
    """One directive line: its offset in the body and its decoded attrs."""

    offset: int
    attrs: dict[str, str]


def parse_chart_directives(body: str) -> list[ParsedChart]:
    """Each line-anchored `::chart{...}` directive of `body`, in order.

    Anchoring on the line start also finds directives inside a `:::row` block,
    whose children sit on lines of their own.
    """
    found: list[ParsedChart] = []
    for line in _LINE_RE.finditer(body):
        attrs: dict[str, str] = {}
        for m in _ATTR_RE.finditer(line.group(1)):
            double, single, bare = m.group(2), m.group(3), m.group(4)
            if double is not None:
                attrs[m.group(1)] = _unescape(double)
            elif single is not None:
                attrs[m.group(1)] = _unescape(single)
            else:
                attrs[m.group(1)] = bare
        found.append(ParsedChart(offset=line.start(), attrs=attrs))
    return found


def directive_networks(attrs: Mapping[str, str]) -> list[str]:
    """The network paths a directive names, `[]` for missing or malformed JSON."""
    try:
        value = json.loads(attrs.get("networks", ""))
    except ValueError:
        return []
    if not isinstance(value, list) or not all(isinstance(p, str) for p in value):
        return []
    return list(value)
