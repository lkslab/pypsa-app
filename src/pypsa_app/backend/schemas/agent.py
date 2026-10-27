"""Agent chat schemas. Message parts are a discriminated union like report blocks."""

from datetime import datetime
from typing import Annotated, Any, Literal, Self, get_args
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

from pypsa_app.backend.models import DEFAULT_SESSION_NAME, MessageStatus, RunStatus
from pypsa_app.backend.referee.verdict import Stage, Verdict
from pypsa_app.backend.schemas.charts import ChartDefinition
from pypsa_app.backend.schemas.common import ListMeta
from pypsa_app.backend.schemas.turn import ToolSpec

# The model-facing skill loader's tool name. A skill cannot be named this.
LOAD_TOOL_NAME = "load_skill"
# One literal per skill, so OpenAPI carries it as an enum.
SkillName = Literal["study", "playground"]
STUDY_SKILL: SkillName = "study"
PLAYGROUND_SKILL: SkillName = "playground"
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
    # Set on a call a nested agent made: the subagent's name and the id of
    # the outer call that dispatched it. Null on the outer agent's own calls.
    agent: str | None = None
    parent_id: str | None = None


KnowledgeDocumentKind = Literal["instructions", "knowledge", "policy", "tools"]


class KnowledgeDocument(BaseModel):
    """One document of a session's context, as text.

    `source` is the file the content came from, relative to its repository:
    this app's for the instructions, the knowledge base's for a card or a
    registry table.
    """

    path: str
    kind: KnowledgeDocumentKind
    title: str
    content: str
    source: str


class SubagentSummary(BaseModel):
    """One subagent a turn can dispatch: its name, source and tools."""

    name: str
    source: str
    tools: list[ToolSpec]


class ToolCallDetail(BaseModel):
    """One stored tool call with the whole return the model read.

    The message list carries a call's 200-character preview only; this is
    what the Context tab shows when a reader expands the call. `result` is
    the return as the tool produced it (a string, or JSON data), null on a
    call whose turn ended before it returned.
    """

    id: str
    message_id: UUID
    name: str
    args: dict[str, Any] = Field(default_factory=dict)
    summary: str = ""
    agent: str | None = None
    parent_id: str | None = None
    result: Any | None = None


class FigureCandidateTrace(BaseModel):
    """One candidate plot of a logged figure decision, as the Figure ranking
    tab plots it.

    `value` is the gate's score (relevance · (1 - p_none) · novelty ·
    stage_fit · (1 - inputs_open/2)); `bar` the value it had to beat to fire
    at its `rank` (cost + rank·delta + margin of its entropy), null past the
    mode's limit. `tier` is set on a candidate that fired.
    """

    row_id: str
    alias: str
    slug: str
    label: str
    family: str
    rank: int
    value: float
    relevance: float
    p_none: float
    prior: float
    novelty: float
    stage_fit: float
    inputs_open: float
    entropy: float
    bar: float | None
    tier: Literal["ref", "board"] | None
    entry_id: str | None


class FigureDecisionTrace(BaseModel):
    """One logged figure decision of a session, numbered from 1.

    `cost` is the gate's cost of interrupting, split into `terms`;
    `fire_bar` the bar of the top-ranked plot at zero entropy and `ref_bar`
    the value a plot needs to reach the chat as a card, both null on a
    decision that `skipped` before the gate. `model_cost` is what the
    decision model charged, in dollars.
    """

    id: UUID
    index: int
    created_at: datetime
    message_id: UUID | None
    mode: Literal["seed", "event", "turn"]
    provider: str
    stage: str | None
    skipped: str | None
    cost: float | None
    terms: dict[str, float]
    fire_bar: float | None
    ref_bar: float | None
    k: int
    model_cost: float | None
    candidates: list[FigureCandidateTrace]


class ReportRefPart(BaseModel):
    """A write to the Project report, rendered as a chip linking it."""

    type: Literal["report-ref"]
    report_id: UUID
    name: str


class SkillPart(BaseModel):
    """A skill the user invoked directly, shown as a chip on their message."""

    type: Literal["skill"]
    name: SkillName


class RunRefPart(BaseModel):
    type: Literal["run-ref"]
    run_id: UUID
    name: str


# A settled monitor's outcome, collapsed onto one status a chip renders
# without reading the model-facing outcome text.
MonitorOutcomeStatus = Literal["finished", "failed", "timed_out", "cancelled"]


class TaskRefPart(BaseModel):
    """A watched background task's settled outcome, as the parent session
    sees it, replayed as a chip instead of the model's own text."""

    type: Literal["task-ref"]
    task_id: UUID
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
    directive: str


class ChartRefPart(BaseModel):
    """A chart a turn put on a board: the chat shows a compact card that
    opens the board's tab (a network's Results, a run's or planned run's
    Inputs) and scrolls to it (lkslab/pypsa-app#495, #496)."""

    type: Literal["chart-ref"]
    project_id: UUID
    scope_kind: Literal["network", "run", "planned", "compare"]
    scope_id: str
    entry_id: UUID
    title: str
    gist: str


# The kinds of question card the consultant can put in the chat.
QuestionKind = Literal["single", "multi", "number", "confirm", "open"]


class QuestionOption(BaseModel):
    """One choice on a question card: the value the specs key takes, the
    label the row shows, one line on what it costs, and whether it is the
    default the card marks."""

    value: str = Field(min_length=1, max_length=120)
    label: str = Field(min_length=1, max_length=160)
    detail: str = Field(default="", max_length=400)
    default: bool = False


class QuestionPreset(BaseModel):
    """One preset chip on a number card: a value and the tag it carries."""

    value: float
    tag: Literal["default", "floor"] | None = None


class NumberField(BaseModel):
    """One row of a number card asked per horizon: the field's name (the
    year), its label and the shipped default shown beside the input."""

    name: str = Field(min_length=1, max_length=40)
    label: str = Field(min_length=1, max_length=80)
    default: float | None = None


class QuestionPart(BaseModel):
    """A scoping question the consultant asked as a card (`ask_user`): one
    specs key, its options, and the kind of answer the card takes. `id` is
    the tool call's id; the user's `answer` part names it. `position` is the
    key's 1-based place among the interview's `total` keys, null for a key
    outside the interview."""

    type: Literal["question"]
    id: str
    key: str
    position: int | None
    total: int
    question: str
    kind: QuestionKind
    options: list[QuestionOption] = Field(default_factory=list)
    presets: list[QuestionPreset] = Field(default_factory=list)
    fields: list[NumberField] = Field(default_factory=list)
    unit: str | None = None
    hint: str | None = None


class AnswerPart(BaseModel):
    """The user's answer to a question card, on their message row. `values`
    are the chosen option values (a number as its string, a per-horizon
    value as `<field>=<number>`); empty when the user typed instead, the
    text then being the row's text part."""

    type: Literal["answer"]
    question_id: str
    key: str
    values: list[str] = Field(default_factory=list)


class CompactionPart(BaseModel):
    """Marks the turn that compacted the history. The summary stays on the row."""

    type: Literal["compaction"]


MessagePart = Annotated[
    TextPart
    | SkillPart
    | ToolCallPart
    | ReportRefPart
    | RunRefPart
    | TaskRefPart
    | ChangeCardPart
    | ChartPart
    | ChartRefPart
    | QuestionPart
    | AnswerPart
    | CompactionPart,
    Field(discriminator="type"),
]


class AgentMessageParts(BaseModel):
    """Everything one message displays. Versioned, a stored blob outlives this code."""

    version: Literal[1] = 1
    parts: list[MessagePart] = Field(default_factory=list)
    # Why a turn ended in status "error", the one line the chat shows beside
    # Retry after a reload as well as live. Null otherwise.
    error: str | None = None


# "event" is a system-injected turn (e.g. a resume payload), fed to the model as user.
MessageRole = Literal["user", "assistant", "event"]


class MonitorResponse(BaseModel):
    """One armed or settled watch over a run or task."""

    id: UUID
    kind: Literal["run", "task"]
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


class AgentSessionResponse(BaseModel):
    id: UUID
    name: str
    # Null means the instance default model.
    model: str | None
    project_id: UUID
    instructions: str | None = None
    study_type: str | None = None
    skills: list[SkillName] = Field(default_factory=list)
    invoked_skills: list[SkillName] = Field(default_factory=list)

    @field_validator("skills", "invoked_skills", mode="before")
    @classmethod
    def _drop_unknown_skills(cls, names: Any) -> Any:
        # A stored name the tree no longer carries is dropped, as the agent loop does.
        if not isinstance(names, list):
            return names
        return [name for name in names if name in SKILL_NAMES]

    created_at: datetime
    updated_at: datetime
    # Set by the route, not the ORM, every currently armed or pending monitor
    # on this session. Kept separate from the ORM's own ``monitor_rows``
    # relationship (see its docstring) to avoid a lazy-load collision under
    # ``from_attributes``.
    monitors: list[MonitorResponse] = Field(default_factory=list)
    # Set by the route: the session's currently streaming assistant message,
    # if any. The only way a client finds a live turn to attach to besides
    # the immediate ``TurnStartedResponse.message_id`` from its own post --
    # the messages list itself is history only.
    live_message_id: UUID | None = None

    model_config = ConfigDict(from_attributes=True)


class AgentSessionCreate(BaseModel):
    """A session always names its project explicitly.

    ``study_type`` is the landing tile the chat was opened from, validated
    against the registry (`is_known_study_type`) and fixed for the session's
    life: there is no field for it on ``AgentSessionUpdate``.
    """

    name: str = Field(default=DEFAULT_SESSION_NAME, min_length=1, max_length=255)
    model: str | None = Field(default=None, max_length=255)
    project_id: UUID
    instructions: str | None = Field(default=None, max_length=64_000)
    study_type: str | None = Field(default=None, max_length=64)


class AgentSessionUpdate(BaseModel):
    """Null model resets the session to the instance default.

    A session's project is fixed at creation, so there is no ``project_id``
    here. An omitted ``instructions`` leaves it alone, null clears it. A null
    ``name`` is a no-op; only a real value renames.
    """

    name: str | None = Field(default=None, max_length=255)
    model: str | None = Field(default=None, max_length=255)
    instructions: str | None = Field(default=None, max_length=64_000)


class AgentSessionAdminResponse(BaseModel):
    """One session as the admin listing sees it, identity and placement, no messages."""

    id: UUID
    name: str
    project_id: UUID
    user_id: UUID
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class AgentSessionListResponse(BaseModel):
    data: list[AgentSessionAdminResponse]
    meta: ListMeta


class AgentMessageResponse(BaseModel):
    id: UUID
    role: MessageRole
    parts: AgentMessageParts
    status: MessageStatus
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

    model_config = ConfigDict(from_attributes=True)


# The cards one turn may put up: a batch the user answers in one message.
MAX_CARDS = 5


class AnswerCreate(BaseModel):
    """The user's answer to one of the session's open question cards: the
    card's id and the values chosen on it. Empty values with text means the
    user typed the answer instead."""

    question_id: str = Field(min_length=1, max_length=120)
    values: list[str] = Field(default_factory=list, max_length=64)


class AgentMessageCreate(BaseModel):
    content: str = Field(max_length=32_000)
    # One entry per open card, at most the batch; the text answers the
    # cards whose entry carries no values.
    answers: list[AnswerCreate] = Field(default_factory=list, max_length=MAX_CARDS)

    @model_validator(mode="after")
    def _content_not_blank(self) -> Self:
        if not self.content.strip() and not any(a.values for a in self.answers):
            msg = "content must not be blank"
            raise ValueError(msg)
        return self


class TurnStartedResponse(BaseModel):
    message_id: UUID


class AgentCancelResponse(BaseModel):
    cancelled: bool


class ActiveVersionRequest(BaseModel):
    # 1-based position among the last reply's completed versions, oldest first.
    index: int = Field(ge=1)


class AgentArtifactCheckResponse(BaseModel):
    """The specs check's verdict at one stage of the harness."""

    stage: Stage
    run_prefixes: list[str]
    specs: Verdict
    passed: bool
