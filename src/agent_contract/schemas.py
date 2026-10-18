"""Wire schemas between pypsa-app and the agent service."""

from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pypsa_app.backend.schemas.turn import (
    ArmedMonitor,
    BackendInfo,
    HistoryEntry,
    KnowledgeConfig,
    ModelConfig,
    MonitorContext,
    ProjectDirInfo,
    RecordedEntry,
    Stage,
    SummaryEntry,
    TextEntry,
    TitlePlan,
    role_config,
)
from runner.percall.cell_run import CellRunRequest
from runner.percall.models import ExecConfig


class AppConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    base_url: str
    turn_token: str


class TurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    message_id: str
    user_id: str
    prompt: str
    history: list[HistoryEntry] = Field(default_factory=list)
    instructions: str | None = None
    skills: list[str] = Field(default_factory=list)
    # The subset of `skills` the user invoked.
    invoked_skills: list[str] = Field(default_factory=list)
    monitors: MonitorContext | None = None
    # A role left out falls back to `chat`, which is required.
    roles: dict[str, ModelConfig]
    app: AppConfig
    exec: ExecConfig | None = None
    project: ProjectDirInfo | None = None
    knowledge: KnowledgeConfig | None = None
    backends: list[BackendInfo] = Field(default_factory=list)
    # True in local mode, where the user may register backends from chat.
    local_mode: bool = False
    # The api's `agent_turn_timeout`, which the agent's job enforces.
    timeout: float = 300.0
    title: TitlePlan | None = None

    @model_validator(mode="after")
    def _check_invoked_skills(self) -> Self:
        extra = set(self.invoked_skills) - set(self.skills)
        if extra:
            msg = f"invoked_skills not in skills: {sorted(extra)}"
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _check_roles(self) -> Self:
        chat = self.roles.get("chat")
        if chat is None:
            msg = "roles must carry a 'chat' model"
            raise ValueError(msg)
        if chat.kind != "chat":
            msg = "the 'chat' role must be a chat model"
            raise ValueError(msg)
        for name, config in self.roles.items():
            if config.kind == "decision" and name != "decision":
                msg = f"role {name!r} cannot use a decision model"
                raise ValueError(msg)
        return self


class CellRunJob(BaseModel):
    """A report cell run the agent runs detached, pushing its events to the api."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    report_id: str
    push_url: str
    token: str
    # The api's `report_run_job_timeout`, which the agent's job enforces.
    timeout: float
    # The run row's created_at (db clock) as a timestamp: the agent keeps the
    # newest of two hand-overs for one report, whatever order they arrive in.
    ordered_at: float
    run: CellRunRequest


class PushEvent(BaseModel):
    """One numbered turn event the agent pushes to the api."""

    seq: int = Field(ge=1)
    event: str
    data: dict[str, Any]


class PushBatch(BaseModel):
    """A contiguous run of events, optionally closing the job. Empty is a keepalive."""

    events: list[PushEvent]
    final: Literal["complete", "error", "cancelled"] | None = None

    @model_validator(mode="after")
    def _contiguous(self) -> Self:
        for prev, event in zip(self.events, self.events[1:], strict=False):
            if event.seq != prev.seq + 1:
                msg = "event seqs must be contiguous"
                raise ValueError(msg)
        return self


class PushAck(BaseModel):
    """The api's answer to a push: how far it holds, and whether to stop."""

    acked_seq: int
    cancel: bool


__all__ = [
    "AppConfig",
    "ArmedMonitor",
    "BackendInfo",
    "CellRunJob",
    "HistoryEntry",
    "KnowledgeConfig",
    "ModelConfig",
    "MonitorContext",
    "ProjectDirInfo",
    "PushAck",
    "PushBatch",
    "PushEvent",
    "RecordedEntry",
    "Stage",
    "SummaryEntry",
    "TextEntry",
    "TitlePlan",
    "TurnRequest",
    "role_config",
]
