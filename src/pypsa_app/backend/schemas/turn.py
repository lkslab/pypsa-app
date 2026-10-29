"""Turn shapes shared by the turn input (services) and the agent's wire request."""

from collections.abc import Mapping
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agent_contract.knowledge import Model
from pypsa_app.backend.schemas.exec import ExecProject
from pypsa_app.backend.schemas.study import Stage

ModelKind = Literal["chat", "decision"]


class ModelConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str
    api_key: str | None = None
    # A `decision` kind carries the full endpoint URL here, used as given.
    base_url: str
    # A `decision` kind is legal only on the `decision` role.
    kind: ModelKind = "chat"


def role_config(roles: Mapping[str, ModelConfig], role: str) -> ModelConfig:
    """The model assigned to `role`, falling back to the primary chat model."""
    return roles.get(role, roles["chat"])


class TextEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["text"] = "text"
    role: Literal["user", "assistant"]
    content: str


class RecordedEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["recorded"] = "recorded"
    messages: list[dict[str, Any]]


class SummaryEntry(BaseModel):
    """A condensed stand-in for the conversation before it."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["summary"] = "summary"
    content: str


HistoryEntry = Annotated[
    TextEntry | RecordedEntry | SummaryEntry, Field(discriminator="kind")
]


class ProjectDirInfo(ExecProject):
    workflow_url: str | None = None
    # The repo basename the workflow url names, profiled or not.
    workflow_model: str | None = None
    # True when the app holds a curated profile for the workflow.
    profiled: bool = False
    # The study stage at turn open (a snapshot); None where no session backs
    # the payload (figure and report jobs).
    stage: Stage | None = None
    # The open study's key vocabulary and settled specs, None without one.
    specs_block: str | None = None


class BackendInfo(BaseModel):
    """A compute backend the user may run on, as the model sees it."""

    model_config = ConfigDict(extra="forbid")

    name: str
    type: str
    # The backend a run lands on when the run tool names none.
    default: bool


class KnowledgeConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    root: str
    model: Model | None = None


class ArmedMonitor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    kind: Literal["run", "task"]
    subject_id: str
    name: str
    started_at: str
    deadline: str | None = None


class MonitorContext(BaseModel):
    model_config = ConfigDict(extra="forbid")

    armed: list[ArmedMonitor] = Field(default_factory=list)
    # One line per monitor settled since the last turn that no event message
    # carried (a cancelled or cleared watch, or one the evaluate phase fired
    # or expired whose delivery has not run yet).
    notes: list[str] = Field(default_factory=list)


class TitlePlan(BaseModel):
    """What the agent titles after a turn: a first title or a drift check."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["first", "drift"]
    user_text: str
    name_project: bool = False
    # The drift check's input: the current title and the recent exchanges.
    state: str | None = None
