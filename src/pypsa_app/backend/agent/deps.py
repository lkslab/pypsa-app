"""Per-turn dependencies threaded through the agent's tools."""

import asyncio
import uuid
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

from pydantic_ai.models import Model

from pypsa_app.backend.agent.events import (
    MAX_CONCURRENT_DELEGATIONS,
    TREE_REQUEST_BUDGET,
    StreamEnd,
    TreeBudget,
    TurnEvent,
)
from pypsa_app.backend.schemas.turn import (
    BackendInfo,
    KnowledgeConfig,
    ModelConfig,
    MonitorContext,
    ProjectDirInfo,
)
from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
from runner.percall.executor import Executor, LocalExecutor
from runner.percall.models import ExecConfig


class JobRef(Protocol):
    """The part of a claimed worker job a runner reads, without importing the model."""

    @property
    def ref_id(self) -> uuid.UUID: ...


@dataclass
class JobSignals:
    """What the worker tells an in-loop runner, ``cancel`` or ``stop``.

    ``stop`` only announces the drain, the grace lapsing cancels the task.
    """

    cancel: asyncio.Event
    stop: asyncio.Event


InLoopRunner = Callable[[JobRef, JobSignals], Coroutine[Any, Any, None]]

Waited = Literal["gone", "cancelled", "finished"]


async def wait_for(
    task: asyncio.Task[None], signals: JobSignals, gone: asyncio.Event
) -> Waited:
    """Wait for `task` to end, or for the row to go or a cancel.

    The worker's stop does not end it, the drain grace is for finishing.
    """
    watchers = [asyncio.create_task(event.wait()) for event in (gone, signals.cancel)]
    try:
        await asyncio.wait({task, *watchers}, return_when=asyncio.FIRST_COMPLETED)
        if gone.is_set():
            return "gone"
        return "finished" if task.done() else "cancelled"
    finally:
        for pending in (task, *watchers):
            pending.cancel()
        # gather still raises if this task is cancelled meanwhile.
        await asyncio.gather(task, *watchers, return_exceptions=True)


@dataclass
class TurnDeps:
    """What a turn's tools run on, reaching the app through `calls`, never over HTTP."""

    user_id: uuid.UUID
    project_id: uuid.UUID
    session_id: uuid.UUID
    message_id: uuid.UUID
    registry: BackendRegistry
    exec_config: ExecConfig | None = None
    project: ProjectDirInfo | None = None
    instructions: str | None = None
    # The skills in effect: the session's at turn start plus each `load_skill`.
    skills: set[str] = field(default_factory=set)
    executor: Executor = field(default_factory=LocalExecutor)
    knowledge: KnowledgeConfig | None = None
    model: Model | None = None
    roles: dict[str, ModelConfig] = field(default_factory=dict)
    monitors: MonitorContext | None = None
    backends: list[BackendInfo] = field(default_factory=list)
    local_mode: bool = False
    # The project holds a solved network, so the figure ranker may attach a
    # chart-ref beneath the reply (the notice `prompt.instruction_blocks` adds).
    figures_possible: bool = False
    halt: str | None = None
    # The keys of this turn's question cards (`ask_user`), in order: the
    # first leaves only the card tool open, the halt notice names them all,
    # and the batch's last card halts the turn.
    asked: list[str] = field(default_factory=list)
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


def tools_open(deps: TurnDeps) -> bool:
    """Whether the turn still offers its tools: no halt, and no question card
    on screen (a card leaves only `ask_user` open, for the batch's rest)."""
    return deps.halt is None and not deps.asked
