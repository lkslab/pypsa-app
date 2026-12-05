"""Agent chat schemas. Message parts are a discriminated union like report blocks."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self, cast, get_args
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    GetJsonSchemaHandler,
    PositiveInt,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)
from pydantic.json_schema import JsonSchemaValue
from pydantic_core import CoreSchema

from pypsa_app.backend.models import DEFAULT_SESSION_NAME, MessageStatus, RunStatus
from pypsa_app.backend.schemas.boards import ScopeKind
from pypsa_app.backend.schemas.charts import ChartDefinition
from pypsa_app.backend.schemas.common import ListMeta
from pypsa_app.backend.schemas.cost import CostBlock
from pypsa_app.backend.schemas.directive import definition_payload
from pypsa_app.backend.schemas.questions import AnswerPart, AskPart, QuestionAnswer
from pypsa_app.backend.schemas.study import BundleReview, Stage

# The model-facing skill loader's tool name. A skill cannot be named this.
LOAD_TOOL_NAME = "load_skill"
# One literal per skill, so OpenAPI carries it as an enum.
SkillName = Literal["study"]
STUDY_SKILL: SkillName = "study"
SKILL_NAMES: frozenset[str] = frozenset(get_args(SkillName))


class TextPart(BaseModel):
    type: Literal["text"]
    text: str = ""


class ToolCallPart(BaseModel):
    type: Literal["tool-call"]
    id: str
    name: str
    args: dict[str, Any] = Field(default_factory=dict)
    summary: str = ""
    # Set on a subagent's own tool call: its agent name and the parent call id.
    agent: str | None = None
    parent_id: str | None = None


class RunRefPart(BaseModel):
    type: Literal["run-ref"]
    run_id: UUID
    name: str


# A settled monitor's outcome, collapsed onto one status a chip renders
# without reading the model-facing outcome text.
MonitorOutcomeStatus = Literal["finished", "failed", "timed_out", "cancelled"]


class CloneRefPart(BaseModel):
    """A watched workflow clone's settled outcome, as the parent session
    sees it, replayed as a chip instead of the model's own text."""

    type: Literal["clone-ref"]
    project_id: UUID
    name: str
    status: MonitorOutcomeStatus
    error: str | None
    started_at: datetime
    finished_at: datetime | None


class ChangedFileEntry(BaseModel):
    """One touched file in a change card. Counts are null for binary files."""

    path: str
    status: str
    additions: int | None
    deletions: int | None


class ChangeCardPart(BaseModel):
    """The files a turn changed in the workflow tree, with the two tree SHAs."""

    type: Literal["change-card"]
    files: list[ChangedFileEntry]
    from_tree: str
    to_tree: str


class ChartPart(BaseModel):
    """A chart a turn created: its definition, drawn live in chat."""

    type: Literal["chart"]
    project_id: UUID
    definition: ChartDefinition
    title: str
    chart_id: str | None = None

    @model_serializer(mode="wrap")
    def _dump(
        self, handler: SerializerFunctionWrapHandler, info: SerializationInfo
    ) -> dict[str, Any]:
        """Dump the definition's `query` and `marks` as set."""
        dumped: dict[str, Any] = handler(self)
        mode: Literal["json", "python"] = "python" if info.mode == "python" else "json"
        dumped["definition"] = definition_payload(self.definition, mode)
        return dumped

    @classmethod
    def __get_pydantic_json_schema__(
        cls, core_schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> JsonSchemaValue:
        """Keep the model's schema, not the serializer's `dict` return annotation."""
        plain = {k: v for k, v in core_schema.items() if k != "serialization"}
        return handler(cast("CoreSchema", plain))


class ReportRefPart(BaseModel):
    """A write to a report, rendered as a chip linking it."""

    type: Literal["report-ref"]
    report_id: UUID
    name: str


class ChartRefPart(BaseModel):
    """A figure the agent placed on a board, rendered as a card opening it."""

    type: Literal["chart-ref"]
    project_id: UUID
    scope_kind: ScopeKind
    scope_id: str
    entry_id: str
    title: str
    gist: str | None = None


class CompactionPart(BaseModel):
    """Marks the turn that compacted the history. The summary stays on the row."""

    type: Literal["compaction"]


MessagePart = Annotated[
    TextPart
    | ToolCallPart
    | RunRefPart
    | CloneRefPart
    | ChangeCardPart
    | ChartPart
    | ReportRefPart
    | ChartRefPart
    | CompactionPart
    | AskPart
    | AnswerPart,
    Field(discriminator="type"),
]


class AgentMessageParts(BaseModel):
    """Everything one message displays. Versioned, a stored blob outlives this code."""

    version: Literal[1] = 1
    parts: list[MessagePart] = Field(default_factory=list)


# "event" is a system-injected turn (e.g. a resume payload), fed to the model as user.
MessageRole = Literal["user", "assistant", "event"]


class MonitorResponse(BaseModel):
    """One armed or settled watch over a run or workflow clone."""

    id: UUID
    kind: Literal["run", "clone"]
    subject_id: UUID
    name: str
    state: Literal["armed", "fired", "expired", "cleared"]
    started_at: datetime
    # Null while armed, stamped once fired/expired/cleared. The client's own
    # one-minute polling backoff for a pending (settled, undelivered) monitor
    # is measured from here.
    settled_at: datetime | None = None
    # Set for a run-kind monitor, null for a task-kind one or a run-kind one
    # whose subject no longer exists (the outer join in active_monitors).
    run_status: RunStatus | None = None


type FailureKind = Literal["budget", "provider", "timeout", "refused", "workdir"]


class MessageFailure(BaseModel):
    """Why a reply settled in error, as the row's ``failure`` column stores it."""

    kind: FailureKind
    message: str
    status: int | None = None


class SessionFields(BaseModel):
    """What a session says about itself, the body of a ``session`` frame."""

    name: str
    # Null means the instance default model.
    model: str | None
    skills: list[SkillName] = Field(default_factory=list)

    @field_validator("skills", mode="before")
    @classmethod
    def _drop_unknown_skills(cls, names: Any) -> Any:
        # A stored name the tree no longer carries is dropped, as the agent loop does.
        if not isinstance(names, list):
            return names
        return [name for name in names if name in SKILL_NAMES]


class AgentSessionSummary(BaseModel):
    """One session as a listing sees it."""

    id: UUID
    name: str
    project_id: UUID
    model: str | None
    # Set on a forked session, null otherwise.
    parent_session_id: UUID | None = None
    parent_message_id: UUID | None = None
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class AgentSessionCreate(BaseModel):
    """A session always names its project explicitly."""

    name: str = Field(default=DEFAULT_SESSION_NAME, min_length=1, max_length=255)
    model: str | None = Field(default=None, max_length=255)
    project_id: UUID
    topic: str | None = Field(default=None, max_length=100)


class AgentSessionUpdate(BaseModel):
    """Null model resets the session to the instance default.

    A session's project is fixed at creation, so there is no ``project_id``
    here. A null ``name`` is a no-op; only a real value renames.
    """

    name: str | None = Field(default=None, max_length=255)
    model: str | None = Field(default=None, max_length=255)


class AgentSessionAdminResponse(AgentSessionSummary):
    """One session as the admin listing sees it, identity and placement, no messages."""

    user_id: UUID
    created_at: datetime


class AgentSessionListResponse(BaseModel):
    data: list[AgentSessionAdminResponse]
    meta: ListMeta


class AgentMessageResponse(BaseModel):
    id: UUID
    role: MessageRole
    # On a reply, the prompt row it answers, shared by regenerated versions.
    prompt_id: UUID | None = None
    parts: AgentMessageParts
    status: MessageStatus
    # Set at settle on a reply that failed, null on every other row.
    failure: MessageFailure | None = None
    # The session log id of the last live frame folded into ``parts``.
    parts_seq: str
    # False on a superseded regenerated reply.
    active: bool
    created_at: datetime
    # Set when the row moved out of "streaming" into a terminal status. Null
    # for a row created already complete, where created_at suffices.
    completed_at: datetime | None = None
    # Null until the turn reports usage.
    input_tokens: int | None = None
    output_tokens: int | None = None
    # Null until the turn reports usage, or if the provider reported none.
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    # The caller's own rating on this message, hydrated by the route from
    # `Feedback`, never the ORM message row itself. None means unrated.
    rating: Literal[1, -1] | None = None
    # Set only on the session's last reply when its prompt has two or more
    # completed versions: this row's 1-based place among them, and their count.
    version_index: int | None = None
    version_count: int | None = None
    # Micro-units the turn cost, null when nothing is priced or it has no usage rows.
    cost: int | None = None

    model_config = ConfigDict(from_attributes=True)


class AgentSessionView(SessionFields):
    """One session in full: its fields, monitors, messages and the log head."""

    id: UUID
    project_id: UUID
    parent_session_id: UUID | None = None
    parent_message_id: UUID | None = None
    created_at: datetime
    updated_at: datetime
    # Set by the service, not the ORM, so it cannot collide with ``monitor_rows``.
    monitors: list[MonitorResponse] = Field(default_factory=list)
    # The active rows, the open one included.
    messages: list[AgentMessageResponse] = Field(default_factory=list)
    # The ledger's spend on the session's messages.
    cost: CostBlock
    # The session log's head when the view was read: the stream starts after it.
    seq: str
    # Input plus output tokens over all the session's messages, null if none report any.
    total_tokens: int | None = None

    model_config = ConfigDict(from_attributes=True)


class StudyView(BaseModel):
    """The open study as the chat pane shows it: bundle, and its stored review."""

    id: UUID
    stage: Stage
    specs: dict[str, Any]
    bundle: dict[str, Any] | None
    review: BundleReview | None
    # The review is of the bundle as it stands now.
    review_current: bool


class SessionStudyResponse(BaseModel):
    study: StudyView | None


TabKind = Literal["network", "report", "run"]


class TabRef(BaseModel):
    kind: TabKind
    # The tab's own id, a report uuid, a network record path or a run uuid.
    id: str = Field(max_length=1024)

    @model_validator(mode="after")
    def _report_id_is_uuid(self) -> Self:
        if self.kind == "report":
            UUID(self.id)
        return self


class MessageContext(BaseModel):
    """What the user had on screen when sending a message."""

    focused: TabRef | None = None
    open: list[TabRef] = Field(default_factory=list, max_length=50)


class AgentMessageCreate(BaseModel):
    content: str = Field(max_length=32_000)
    context: MessageContext | None = None
    answers: list[QuestionAnswer] = Field(default_factory=list)


class TurnStartedResponse(BaseModel):
    message_id: UUID


class AgentCancelResponse(BaseModel):
    cancelled: bool


class ActiveVersionRequest(BaseModel):
    # 1-based position among the last reply's completed versions, oldest first.
    index: int = Field(ge=1)


class TopicTile(BaseModel):
    """One study topic offered on the new-chat hero."""

    id: str
    title: str
    question: str


class ChatChartRef(BaseModel):
    """A chart of this chat, by the `chart_id` its create_chart result carried."""

    surface: Literal["chat"]
    chart: str


class BoardChartRef(BaseModel):
    """A figure on a board, by slug or entry id. `scope` is None for the map only."""

    surface: Literal["board"]
    board: ScopeKind
    scope: str | None = None
    entry: str


class ReportChartRef(BaseModel):
    """A chart of a report: its slug and the 1-based place among its `::chart` lines."""

    surface: Literal["report"]
    report: str
    chart: PositiveInt


ChartRef = Annotated[
    ChatChartRef | BoardChartRef | ReportChartRef, Discriminator("surface")
]
