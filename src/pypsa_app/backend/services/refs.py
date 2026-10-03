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


def network_ref(network_id: UUID) -> str:
    return f':network{{id="{network_id}"}}'


def report_ref(report_id: UUID) -> str:
    return f':report{{id="{report_id}"}}'


def parse_entity_ref_offsets(text: str) -> list[tuple[int, EntityRef]]:
    """[(offset, (kind, id))] from every `:run{id="..."}`/`:network{...}`/
    `:report{...}` directive in text, in order, duplicates kept.
    `:task{id="x"}` (an unknown kind) and `:run{}` (no id attribute) never
    match, they stay literal text."""
    return [(m.start(), (m[1], m[2])) for m in _ENTITY_REF_RE.finditer(text)]
