"""Parsing the JSONL event stream the logger plugin writes.

The wire format is one JSON object per line, typed by
`runner/plugin/snakemake_logger_plugin_pypsa_app/events.py`, which also writes
it. `parse_events` is the read side, shared by anything that tails or replays
`events.jsonl`.
"""

from __future__ import annotations

import logging
from typing import Annotated

from pydantic import ConfigDict, Field, TypeAdapter, ValidationError

from runner.plugin.snakemake_logger_plugin_pypsa_app.events import (
    SCHEMA_VERSION,
    Benchmark,
    Error,
    JobError,
    JobFinished,
    JobInfo,
    JobStarted,
    Progress,
    Rulegraph,
    Sacct,
    Section,
    WorkflowStarted,
    serialize,
)

logger = logging.getLogger(__name__)

RunEvent = (
    WorkflowStarted
    | Rulegraph
    | JobInfo
    | JobStarted
    | JobFinished
    | JobError
    | Progress
    | Error
    | Benchmark
)

_ADAPTER: TypeAdapter[RunEvent] = TypeAdapter(
    Annotated[RunEvent, Field(discriminator="event")],
    config=ConfigDict(extra="forbid"),
)


def parse_events(text: str) -> list[RunEvent]:
    """Validate one event per non-empty line.

    A line that is not JSON or not a valid event is skipped with a WARNING
    naming its line number. This never raises, since a run's events file may
    be read mid-write.
    """
    events: list[RunEvent] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            events.append(_ADAPTER.validate_json(line))
        except ValidationError as exc:
            first = exc.errors()[0]
            loc = ".".join(map(str, first["loc"]))
            detail = f"{first['type']} at {loc}" if loc else first["msg"]
            logger.warning("Skipping invalid event on line %d: %s", lineno, detail)
    return events


__all__ = [
    "SCHEMA_VERSION",
    "Benchmark",
    "Error",
    "JobError",
    "JobFinished",
    "JobInfo",
    "JobStarted",
    "Progress",
    "Rulegraph",
    "RunEvent",
    "Sacct",
    "Section",
    "WorkflowStarted",
    "parse_events",
    "serialize",
]
