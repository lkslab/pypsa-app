"""The turn stream's wire vocabulary, one model per SSE event keyed by ``event``."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, TypeAdapter

from pypsa_app.backend.schemas.agent import MessagePart
from pypsa_app.backend.schemas.boards import ScopeKind

type Resource = Literal[
    "runs",
    "session",
    "project-contents",
    "workflow",
    "workdir",
    "networks",
    "reports",
    "boards",
]
type Outcome = Literal["complete", "error", "cancelled", "interrupted"]
type FailureKind = Literal["budget", "provider", "timeout", "refused"]


class SnapshotEvent(BaseModel):
    """The parts folded so far, sent first to a fresh joiner."""

    event: Literal["snapshot"] = "snapshot"
    parts: list[MessagePart]


class TextDeltaEvent(BaseModel):
    event: Literal["text-delta"] = "text-delta"
    delta: str


class PartEvent(BaseModel):
    """A part set at ``index``, appended when new and replaced when it exists."""

    event: Literal["part"] = "part"
    index: int
    part: MessagePart


class ToolResultEvent(BaseModel):
    event: Literal["tool-result"] = "tool-result"
    id: str
    summary: str
    touched: list[Resource]


class UsageEvent(BaseModel):
    event: Literal["usage"] = "usage"
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int


class TitleEvent(BaseModel):
    event: Literal["title"] = "title"
    session_title: str | None
    project_name: str | None
    project_id: UUID


class BoardEvent(BaseModel):
    """Entries the figure ranker put on one board this turn, the ref tier and
    the board tier alike: the board is stale and its tab has something new."""

    event: Literal["board"] = "board"
    project_id: UUID
    scope_kind: ScopeKind
    scope_id: str
    entry_ids: list[UUID]


class FailureEvent(BaseModel):
    event: Literal["failure"] = "failure"
    kind: FailureKind
    message: str
    status: int | None = None


class DoneEvent(BaseModel):
    event: Literal["done"] = "done"
    outcome: Outcome


type WireEvent = Annotated[
    SnapshotEvent
    | TextDeltaEvent
    | PartEvent
    | ToolResultEvent
    | UsageEvent
    | TitleEvent
    | BoardEvent
    | FailureEvent
    | DoneEvent,
    Field(discriminator="event"),
]

WIRE_EVENT: TypeAdapter[WireEvent] = TypeAdapter(WireEvent)
