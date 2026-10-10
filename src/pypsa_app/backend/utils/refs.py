"""Builders for inline reference directives like `:run{id="..."}`, distinct
from the block `::plot{...}` directives in `services/plots/service.py`, plus
the parser that finds them in a document.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from uuid import UUID

# Inline entity references, e.g. `:run{id="..."}`.
ENTITY_REF_KINDS: frozenset[str] = frozenset({"run", "network", "report"})
EntityRef = tuple[str, str]  # (kind, id) as written
_ENTITY_REF_RE = re.compile(
    r":(" + "|".join(sorted(ENTITY_REF_KINDS)) + r')\{id="([^"\n]*)"\}'
)


def run_ref(run_id: UUID) -> str:
    return f':run{{id="{run_id}"}}'


# `"` and newline cannot sit inside the directive's quoted id, so a path carrying
# either (or the escape character itself) is percent-encoded on write and decoded
# on parse.
_ESCAPES = {"%": "%25", '"': "%22", "\n": "%0A"}
_UNESCAPE_RE = re.compile(r"%(25|22|0A)")


def _escape_id(value: str) -> str:
    return "".join(_ESCAPES.get(ch, ch) for ch in value)


def _unescape_id(value: str) -> str:
    return _UNESCAPE_RE.sub(lambda m: chr(int(m[1], 16)), value)


def network_ref(path: str) -> str:
    return f':network{{id="{_escape_id(path)}"}}'


def report_ref(report_id: UUID) -> str:
    return f':report{{id="{report_id}"}}'


def parse_entity_ref_offsets(text: str) -> list[tuple[int, EntityRef]]:
    """Offset and (kind, id) of each entity-ref directive in text, in order.

    Duplicates are kept.
    """
    return [
        (m.start(), (m[1], _unescape_id(m[2]))) for m in _ENTITY_REF_RE.finditer(text)
    ]
