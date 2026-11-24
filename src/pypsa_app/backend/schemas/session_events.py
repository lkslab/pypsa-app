"""The session stream's wire vocabulary, one frame per SSE event keyed by ``event``."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, TypeAdapter

from pypsa_app.backend.schemas.agent import (
    AgentMessageResponse,
    MessagePart,
    MonitorResponse,
    SessionFields,
)

type Resource = Literal[
    "runs",
    "session",
    "project-contents",
    "workflow",
    "workdir",
    "networks",
    "reports",
    "boards",
    "study",
]


class MessageFrame(BaseModel):
    """A full row upsert: on creation, on moving to streaming and at settle."""

    event: Literal["message"] = "message"
    message: AgentMessageResponse


class TextDeltaFrame(BaseModel):
    event: Literal["text-delta"] = "text-delta"
    message_id: UUID
    delta: str


class PartFrame(BaseModel):
    """A part set at ``index``, appended when new and replaced when it exists."""

    event: Literal["part"] = "part"
    message_id: UUID
    index: int
    part: MessagePart


class ToolResultFrame(BaseModel):
    event: Literal["tool-result"] = "tool-result"
    message_id: UUID
    id: str
    summary: str
    touched: list[Resource]


class SessionFrame(SessionFields):
    """The session's own fields after a rename, model change or skill load."""

    event: Literal["session"] = "session"


class ProjectFrame(BaseModel):
    """The project's generated name."""

    event: Literal["project"] = "project"
    project_id: UUID
    name: str


class MonitorsFrame(BaseModel):
    """The full monitor list, sent on every monitor change."""

    event: Literal["monitors"] = "monitors"
    monitors: list[MonitorResponse]


type WireFrame = Annotated[
    MessageFrame
    | TextDeltaFrame
    | PartFrame
    | ToolResultFrame
    | SessionFrame
    | ProjectFrame
    | MonitorsFrame,
    Field(discriminator="event"),
]

WIRE_FRAME: TypeAdapter[WireFrame] = TypeAdapter(WireFrame)
