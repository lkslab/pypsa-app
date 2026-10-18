"""Parsing helpers for the JSONL event stream the logger plugin writes.

The wire format is one JSON object per line (see
`runner/plugin/snakemake_logger_plugin_pypsa_app.py` for the writer).
These helpers are the read side, shared by anything that tails or replays
`events.jsonl`.
"""

from __future__ import annotations

import json
import logging
from typing import Any

logger = logging.getLogger(__name__)

RunEvent = dict[str, Any]


def parse_events(text: str) -> list[RunEvent]:
    """Parse one JSON object per non-empty line.

    A malformed line is skipped with a WARNING naming its line number. This
    never raises, since a run's events file may be read mid-write.
    """
    events: list[RunEvent] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            logger.warning("Skipping malformed event on line %d", lineno)
            continue
        if isinstance(parsed, dict):
            events.append(parsed)
        else:
            logger.warning("Skipping malformed event on line %d", lineno)
    return events
