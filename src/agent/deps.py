"""Per-turn dependencies threaded through the agent's tools."""

from dataclasses import dataclass, field

import httpx
from pydantic_ai.models import Model

from agent.executor import Executor, LocalExecutor
from agent.schemas import ExecConfig, KnowledgeConfig, ProjectDirInfo


@dataclass
class TurnDeps:
    app_base_url: str
    turn_token: str
    http: httpx.AsyncClient
    exec_config: ExecConfig | None = None
    project: ProjectDirInfo | None = None
    instructions: str | None = None
    executor: Executor = field(default_factory=LocalExecutor)
    knowledge: KnowledgeConfig | None = None
    model: Model | None = None


def headers(deps: TurnDeps) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {deps.turn_token}",
        "Accept": "application/json",
    }
