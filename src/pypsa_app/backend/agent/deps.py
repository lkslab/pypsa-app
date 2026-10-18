"""Per-turn dependencies threaded through the agent's tools."""

import asyncio
from dataclasses import dataclass, field
from typing import Any

import httpx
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
from runner.percall.executor import Executor, LocalExecutor
from runner.percall.models import ExecConfig


@dataclass
class TurnDeps:
    app_base_url: str
    turn_token: str
    http: httpx.AsyncClient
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


def headers(deps: TurnDeps) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {deps.turn_token}",
        "Accept": "application/json",
    }


def json_dict(response: httpx.Response) -> dict[str, Any]:
    """A back-channel response's JSON body, typed as an object."""
    body: dict[str, Any] = response.json()
    return body


def json_list(response: httpx.Response) -> list[dict[str, Any]]:
    """A back-channel response's JSON body, typed as a list of objects."""
    body: list[dict[str, Any]] = response.json()
    return body
