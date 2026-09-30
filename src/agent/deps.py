"""Per-turn dependencies threaded through the agent's tools."""

import asyncio
from dataclasses import dataclass, field
from typing import Any

import httpx
from pydantic_ai.models import Model

from agent.events import (
    MAX_CONCURRENT_DELEGATIONS,
    TREE_REQUEST_BUDGET,
    StreamEnd,
    TreeBudget,
    TurnEvent,
)
from agent.executor import Executor, LocalExecutor
from agent.schemas import ExecConfig, KnowledgeConfig, MonitorContext, ProjectDirInfo


@dataclass
class TurnDeps:
    app_base_url: str
    turn_token: str
    http: httpx.AsyncClient
    exec_config: ExecConfig | None = None
    project: ProjectDirInfo | None = None
    instructions: str | None = None
    active_agent: str | None = None
    # The landing tile the session was opened from, see agent.study_types.
    study_type: str | None = None
    # The skills in effect at turn start (agent.skillset), and how many of
    # the run's messages are replayed history, so a load in this run is told
    # from an earlier one.
    skills: frozenset[str] = frozenset()
    history_len: int = 0
    executor: Executor = field(default_factory=LocalExecutor)
    knowledge: KnowledgeConfig | None = None
    model: Model | None = None
    monitors: MonitorContext | None = None
    halt: str | None = None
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


def back_channel_error(response: httpx.Response) -> str:
    """Pull the server's detail string off a non-2xx back-channel response."""
    try:
        body = response.json()
    except ValueError:
        return response.text or f"request failed with status {response.status_code}"
    if isinstance(body, dict):
        return str(body.get("detail", body))
    return str(body)


def json_dict(response: httpx.Response) -> dict[str, Any]:
    """A back-channel response's JSON body, typed as an object."""
    body: dict[str, Any] = response.json()
    return body


def json_list(response: httpx.Response) -> list[dict[str, Any]]:
    """A back-channel response's JSON body, typed as a list of objects."""
    body: list[dict[str, Any]] = response.json()
    return body
