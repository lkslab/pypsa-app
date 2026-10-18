"""Per-turn dependencies threaded through the agent's tools."""

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Protocol

from pydantic_ai.models import Model

from agent_contract.schemas import (
    BackendInfo,
    KnowledgeConfig,
    ModelConfig,
    MonitorContext,
    ProjectDirInfo,
)
from pypsa_app.backend.agent.events import (
    MAX_CONCURRENT_DELEGATIONS,
    TREE_REQUEST_BUDGET,
    StreamEnd,
    TreeBudget,
    TurnEvent,
)
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from runner.percall.executor import Executor, LocalExecutor
from runner.percall.models import ExecConfig


class JobRef(Protocol):
    """The part of a claimed worker job a runner reads: the row it was enqueued for.

    The worker's `Job` satisfies it, so the agent never imports the model.
    """

    @property
    def ref_id(self) -> uuid.UUID: ...


@dataclass
class TurnDeps:
    """What a turn's tools run on: who it is for, the services' registry and
    the per-turn config. Tools reach the app through `calls`, never over HTTP.
    """

    user_id: uuid.UUID
    project_id: uuid.UUID
    session_id: uuid.UUID
    message_id: uuid.UUID
    registry: BackendRegistry
    exec_config: ExecConfig | None = None
    project: ProjectDirInfo | None = None
    instructions: str | None = None
    skills: set[str] = field(default_factory=set)
    # The subset of `skills` the user invoked, read only by the catalog.
    invoked_skills: frozenset[str] = frozenset()
    executor: Executor = field(default_factory=LocalExecutor)
    knowledge: KnowledgeConfig | None = None
    model: Model | None = None
    roles: dict[str, ModelConfig] = field(default_factory=dict)
    monitors: MonitorContext | None = None
    backends: list[BackendInfo] = field(default_factory=list)
    local_mode: bool = False
    halt: str | None = None
    run_reads: set[str] = field(default_factory=set)
    events: asyncio.Queue[TurnEvent | StreamEnd] = field(default_factory=asyncio.Queue)
    budget: TreeBudget = field(default_factory=lambda: TreeBudget(TREE_REQUEST_BUDGET))
    slots: asyncio.Semaphore = field(
        default_factory=lambda: asyncio.Semaphore(MAX_CONCURRENT_DELEGATIONS)
    )


def halt_turn(deps: TurnDeps, reason: str) -> None:
    """Stop offering tools for the rest of the turn. First reason wins."""
    if deps.halt is None:
        deps.halt = reason
