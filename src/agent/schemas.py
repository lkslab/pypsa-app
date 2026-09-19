"""Wire schemas between pypsa-app and the agent service."""

from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, Field, model_validator


class ModelConfig(BaseModel):
    model: str
    api_key: str | None = None
    base_url: str


class AppConfig(BaseModel):
    base_url: str
    turn_token: str


class TextEntry(BaseModel):
    kind: Literal["text"] = "text"
    role: Literal["user", "assistant"]
    content: str


class RecordedEntry(BaseModel):
    kind: Literal["recorded"] = "recorded"
    messages: list[dict[str, Any]]


HistoryEntry = Annotated[TextEntry | RecordedEntry, Field(discriminator="kind")]


class ExecConfig(BaseModel):
    python: str
    timeout: int
    output_cap: int
    default_repo_url: str
    dryrun_timeout: int


class ProjectDirInfo(BaseModel):
    project_id: str
    workflow_url: str | None = None
    workdir: str


class KnowledgeConfig(BaseModel):
    root: str


class ArmedMonitor(BaseModel):
    id: str
    kind: Literal["run", "task"]
    subject_id: str
    name: str
    started_at: str
    deadline: str | None = None


class MonitorContext(BaseModel):
    armed: list[ArmedMonitor] = Field(default_factory=list)
    # One line per monitor settled since the last turn that no event message
    # carried (a cancelled or cleared watch, or one the reconcile tick fired
    # or expired but never got to deliver as its own turn).
    notes: list[str] = Field(default_factory=list)


class SubagentBlock(BaseModel):
    """A dispatched subagent call, replayed as a turn of its own.

    `depth` counts nesting (a subagent's own dispatch of a peer increments
    it), checked against `agent.subagents.DEPTH_CAP` before any run starts.
    """

    name: str
    input: dict[str, Any]
    call_id: str | None = None
    depth: int = 1


class TurnRequest(BaseModel):
    session_id: str
    message_id: str
    user_id: str
    prompt: str | None = None
    subagent: SubagentBlock | None = None
    history: list[HistoryEntry] = Field(default_factory=list)
    instructions: str | None = None
    active_skill: str | None = None
    monitors: MonitorContext | None = None
    model: ModelConfig
    app: AppConfig
    exec: ExecConfig | None = None
    project: ProjectDirInfo | None = None
    knowledge: KnowledgeConfig | None = None

    @model_validator(mode="after")
    def _prompt_xor_subagent(self) -> Self:
        """`prompt` is required exactly when `subagent` is absent.

        A subagent-block payload derives its own prompt from the input
        (`render_prompt`), so carrying both would leave one silently ignored.
        """
        if self.subagent is None:
            if not self.prompt:
                msg = "prompt is required when subagent is not set"
                raise ValueError(msg)
        elif self.prompt is not None:
            msg = "prompt must not be set together with subagent"
            raise ValueError(msg)
        return self
