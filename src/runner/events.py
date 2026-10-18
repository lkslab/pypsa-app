"""Parse the JSONL event stream the logger plugin writes."""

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
    """Validate one event per non-empty line, skipping invalid lines with a WARNING.

    Never raises, since the events file may be read mid-write.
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
