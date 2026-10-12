"""The `::chart{id="..."}` report directive: write and parse."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import uuid

__all__ = ["chart_directive", "parse_chart_directives"]

_CHART_DIRECTIVE_RE = re.compile(
    r'^::chart\{.*?\bid="([0-9a-f]{32})".*\}\s*$', re.MULTILINE
)


def chart_directive(chart_id: uuid.UUID) -> str:
    """The directive line that draws `chart_id` in a report."""
    return f'::chart{{id="{chart_id.hex}"}}'


def parse_chart_directives(body: str) -> list[tuple[int, str]]:
    """`(offset, id)` of each line-anchored `::chart{...}` directive carrying an id.

    Anchoring on the line start also finds directives inside a `:::row` block,
    whose children sit on lines of their own.
    """
    return [(m.start(), m.group(1)) for m in _CHART_DIRECTIVE_RE.finditer(body)]
