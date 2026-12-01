"""Read-model schemas for the console API."""

from __future__ import annotations

from datetime import datetime  # noqa: TC003 - pydantic needs it for the fields below
from typing import Any, Literal
from uuid import UUID  # noqa: TC003 - pydantic needs it for the field below

from pydantic import BaseModel, Field

from testbench.evals.outcome import StudySnapshot  # noqa: TC001 - pydantic needs it


class SessionRow(BaseModel):
    """One row of the merged session list: app, span and eval-batch fields."""

    id: str
    name: str | None
    model: str | None
    project_id: str | None
    created_at: datetime | None
    updated_at: datetime | None
    known_to_app: bool
    # Hashed owner and project from the latest turn span, None without one.
    owner_hash: str | None = None
    project_hash: str | None = None
    turns: int
    input_tokens: int
    output_tokens: int
    last_span_at: datetime | None
    last_activity: datetime | None
    batch: str | None
    interview: str | None
    status: str | None
    # True when an eval interview owns the session, so real-user views skip it.
    eval: bool = False


class TurnUsage(BaseModel):
    """Token usage summed across every `chat` span of a turn's trace."""

    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int


class Turn(BaseModel):
    """One assistant turn: the app's message row joined to its trace's `turn` span."""

    session_id: str
    message_id: str
    kind: Literal["user", "resume", "unknown"]
    user_text: str | None
    assistant_text: str | None
    status: str | None
    created_at: datetime | None
    trace_id: str | None
    started_at: datetime | None
    wall_ms: int | None
    usage: TurnUsage
    tool_calls: int
    tool_names: list[str]
    bundle_submitted: bool
    error: bool


class SpanNode(BaseModel):
    """One span in a trace's tree, nested by `parent_span_id`."""

    span_id: str
    parent_span_id: str | None
    name: str
    operation: str | None
    kind: int
    status_code: int
    start_ns: int
    end_ns: int
    duration_ms: float
    model: str | None
    tool_name: str | None
    agent_name: str | None
    input_tokens: int | None
    output_tokens: int | None
    children: list[SpanNode]


class PromptDocument(BaseModel):
    """The turn's first model request, reconstructed as a deterministic document."""

    session_id: str
    message_id: str
    span_id: str
    model: str | None
    instructions: str
    tools: list[str]
    text: str


class PromptDiff(BaseModel):
    """A unified diff of two `PromptDocument`s' `text`, empty when identical."""

    a: PromptDocument
    b: PromptDocument
    diff: str


class SessionRun(BaseModel):
    """One run a turn kicked off, as referenced from its message part."""

    run_id: str
    name: str
    message_id: str
    status: str | None  # None when the app's run detail was unavailable


class SessionFigure(BaseModel):
    """One chart a turn placed, as referenced from its message part."""

    kind: Literal["chart", "chart-ref"]  # inline definition or board figure
    title: str
    # A chart's source discriminator, or a chart-ref's board path
    # `<scope_kind>/<scope_id>/<entry_id>`.
    source: str
    message_id: str


class SessionArtifact(BaseModel):
    """One of the session's named artifacts (`specs.yaml`, `bundle.yaml`)."""

    name: str
    content: str | None


class ArtifactsView(BaseModel):
    """The session's study specs and bundle, plus its snapshot at each stage."""

    artifacts: list[SessionArtifact]  # specs.yaml, bundle.yaml in order
    snapshots: list[StudySnapshot]  # scoping, pre-bundle, post-oracle in order


class ModelsResponse(BaseModel):
    """The app's assistant capability, folded from its version payload."""

    agent: str  # the app's agent capability state
    models: list[str]


class SpanDetail(BaseModel):
    """One span's full detail: `SpanNode`'s fields minus `children`, plus raw data."""

    span_id: str
    parent_span_id: str | None
    name: str
    operation: str | None
    kind: int
    status_code: int
    start_ns: int
    end_ns: int
    duration_ms: float
    model: str | None
    tool_name: str | None
    agent_name: str | None
    input_tokens: int | None
    output_tokens: int | None
    session_id: str | None
    message_id: str | None
    trace_id: str
    status_message: str | None
    scope: str | None
    attributes: dict[str, Any]
    resource: dict[str, Any]


class Persona(BaseModel):
    """One packaged persona, as offered to the console's act-as-user UI."""

    key: str
    kind: str  # concept | app | network | study
    label: str  # "<kind>: <key> (<country>)", the pick list's line
    topic: str | None
    country: str | None
    slug: str | None
    opener: str
    has_followup: bool


class NewSessionRequest(BaseModel):
    """A console-initiated session, forwarded to the app almost verbatim."""

    project_id: UUID | None = None
    name: str | None = None
    model: str | None = None
    instructions: str | None = None


class ComposeRequest(BaseModel):
    """One message to post as the acting user."""

    content: str = Field(min_length=1)


class SimReplyRequest(BaseModel):
    """Which persona should draft the next user reply."""

    persona: str
