"""The turn and cell run event vocabulary the agent emits and the sinks persist."""

from typing import Literal

EventName = Literal[
    "text-delta",
    "tool-call",
    "tool-result",
    "chart",
    "report-ref",
    "change-card",
    "compaction",
    "title",
    "usage",
    "history",
    "delegation-start",
    "delegation-end",
    "error",
    "done",
    "snapshot",
]
CellEventName = Literal["started", "cell", "end"]
Outcome = Literal["complete", "error", "cancelled", "interrupted"]

# Events that close the open text part, so persisting through one is safe.
BOUNDARY_EVENTS: frozenset[str] = frozenset(
    {"tool-call", "tool-result", "change-card", "compaction", "chart", "report-ref"}
)
# Events no viewer reads, so they never enter the turn log.
UNLOGGED_EVENTS: frozenset[str] = frozenset(
    {"history", "delegation-start", "delegation-end"}
)
