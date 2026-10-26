"""Turn shapes shared by the turn input (services) and the agent's wire request."""

from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agent_contract.knowledge import Model
from runner.percall.models import ExecProject
from runner.percall.policy import MountPolicy

ModelKind = Literal["chat", "decision"]


class ModelConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    model: str
    api_key: str | None = None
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


Stage = Literal["scoping", "pre-bundle", "post-oracle"]


WorkflowStatus = Literal["absent", "cloning", "ready", "failed"]


class SnapshotInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    count: int
    start: str | None = None
    end: str | None = None
    freq: str | None = None


class ProjectNetwork(BaseModel):
    """One network of the project as the landing block lists it."""

    model_config = ConfigDict(extra="forbid")

    # The project-relative record path, the key every network tool takes.
    path: str
    name: str = ""
    # Optimisation results in the record (optimised capacities or flows).
    solved: bool = False
    # The study run that produced it, None for a network the user brought.
    run_id: str | None = None
    snapshots: SnapshotInfo | None = None
    bus_carriers: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)
    # The record's host path, the one deliberate path exposure in the payload:
    # the VM mounts it read-only for figure scripts (`runner.percall.vm`).
    record_path: str | None = None
    # Added to the project after the session's last completed reply, so the
    # landing block can mark it; False on a session's first turn.
    new_since_reply: bool = False
    # The catalogue plots the record can draw, by slug, and those on its
    # Results board at the current record version (lkslab/pypsa-app#495).
    plots: list[str] = Field(default_factory=list)
    board: list[str] = Field(default_factory=list)


class StudyInputs(BaseModel):
    """The input plots of a study's Inputs scope as Bob reads them
    (lkslab/pypsa-app#496): the scope, the countries its maps frame, the
    plots the store can draw, those on the board, and the ones waiting."""

    model_config = ConfigDict(extra="forbid")

    scope_kind: Literal["planned", "run"]
    row_head: str
    """The `show_plots` row id before `#<slug>`."""
    name: str
    countries: list[str] | None = None
    plots: list[str] = Field(default_factory=list)
    board: list[str] = Field(default_factory=list)
    waiting: list[str] = Field(default_factory=list)
    """`<slug>: <reason>` for each plot the store cannot draw yet."""


class RunComparisons(BaseModel):
    """A run's comparisons as Bob reads them: the run, its scenario networks
    in the order they are compared (the first the reference), the
    comparisons they can draw and those on its Compare board."""

    model_config = ConfigDict(extra="forbid")

    run_id: str
    row_head: str
    """The `show_plots` row id before `#<slug>`."""
    name: str
    networks: list[str] = Field(default_factory=list)
    plots: list[str] = Field(default_factory=list)
    board: list[str] = Field(default_factory=list)


class ProjectDirInfo(ExecProject):
    workflow_url: str | None = None
    # Where the project's workflow clone stands at turn start, the backend's
    # `workflow_status`: the instruction text branches on it, so a failed
    # clone is relayed to the user rather than re-queued turn after turn.
    workflow_status: WorkflowStatus = "absent"
    # The failed clone's reason, client-facing text, when status is "failed".
    workflow_error: str | None = None
    # The repo basename the workflow url names, profiled or not.
    workflow_model: str | None = None
    # True when the app holds a curated profile for the workflow.
    profiled: bool = False
    # Where the session's study stands, computed by the backend from its
    # artifacts at turn start; picks the instruction block and the tools.
    stage: Stage = "scoping"
    # The landing state Bob reads: the project's networks and the session's
    # specs.yaml as written (None before anything wrote it). Richer entries
    # than the base `ExecProject` carries; `record_paths` below keeps the
    # percall seam's contract (every path readable) by filtering the missing.
    networks: list[ProjectNetwork] = Field(default_factory=list)  # type: ignore[assignment]
    specs: str | None = None
    # A study session's input plots, None outside a study.
    inputs: StudyInputs | None = None
    # Each run with two or more solved scenarios, set side by side.
    comparisons: list[RunComparisons] = Field(default_factory=list)

    def record_paths(self) -> list[Path]:
        """The project's network records, as host paths for a VM's
        read-only mounts (`runner.percall.vm.tool_volumes`)."""
        return [Path(n.record_path) for n in self.networks if n.record_path]

    def policy(self, *, workdir_readonly: bool) -> MountPolicy:
        """The base policy over `record_paths`, a network without a record skipped."""
        return MountPolicy(
            readonly_paths=tuple(str(p) for p in self.record_paths()),
            workdir_readonly=workdir_readonly,
        )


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
    # carried (a cancelled or cleared watch, or one the reconcile tick fired
    # or expired but never got to deliver as its own turn).
    notes: list[str] = Field(default_factory=list)


class TitlePlan(BaseModel):
    """What the agent titles after a turn: a first title or a drift check."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["first", "drift"]
    user_text: str
    name_project: bool = False
    # The drift check's input: the current title and the recent exchanges.
    state: str | None = None


class ToolSpec(BaseModel):
    """One tool as the model sees it."""

    name: str
    description: str
    parameters: dict[str, Any]
