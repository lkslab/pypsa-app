"""The subagents an observer can inspect, by name.

Each nested agent registers here with the instruction text it runs on and a
way to build stand-in deps, so the Context tab can list the very
instructions and tool definitions a subagent reads (`knowledge_docs`), the
way it lists the outer agent's. Kept apart from `subagent.py`, which the
nested agents import: this module imports them.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic_ai import Agent

from agent.deps import TurnDeps
from agent.plotter import PLOTTER_INSTRUCTIONS, PlotterDeps, plotter_agent


@dataclass(frozen=True)
class SubagentSpec:
    """One nested agent as an observer sees it."""

    name: str
    agent: Agent[Any, Any]
    instructions: str
    # Where the instructions and tools live in this repo.
    source: str
    # Stand-in deps for listing the tools; no request is ever made with them.
    stub_deps: Callable[[TurnDeps], Any]


SUBAGENTS: dict[str, SubagentSpec] = {
    "plotter": SubagentSpec(
        name="plotter",
        agent=plotter_agent,
        instructions=PLOTTER_INSTRUCTIONS,
        source="src/agent/plotter.py",
        stub_deps=lambda deps: PlotterDeps(turn=deps, source={}, reference="auto"),
    ),
}
