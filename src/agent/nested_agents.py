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

from agent.assumptions_planner import PLANNER_INSTRUCTIONS, PlannerDeps, planner_agent
from agent.deps import TurnDeps
from agent.diagnostician import (
    DIAGNOSTICIAN_INSTRUCTIONS,
    DiagnosticianDeps,
    diagnostician_agent,
)
from agent.network_analyst import NETWORK_INSTRUCTIONS, NetworkDeps, network_agent
from agent.policy_researcher import POLICY_INSTRUCTIONS, PolicyDeps, policy_agent
from agent.results_analyst import RESULTS_INSTRUCTIONS, ResultsDeps, results_agent
from agent.runner import RUNNER_INSTRUCTIONS, RunnerDeps, runner_agent
from agent.scoper import SCOPER_INSTRUCTIONS, ScoperDeps, scoper_agent


@dataclass(frozen=True)
class SubagentSpec:
    """One nested agent as an observer sees it."""

    name: str
    agent: Agent[Any, Any]
    instructions: str
    # Where the instructions live in this repo: the agent's context-tree file.
    source: str
    # Where its tools live: the agent's own module.
    tools_source: str
    # Stand-in deps for listing the tools; no request is ever made with them.
    stub_deps: Callable[[TurnDeps], Any]


SUBAGENTS: dict[str, SubagentSpec] = {
    "scoper": SubagentSpec(
        name="scoper",
        agent=scoper_agent,
        instructions=SCOPER_INSTRUCTIONS,
        source="src/agent/context/agents/scoper.md",
        tools_source="src/agent/scoper.py",
        stub_deps=lambda deps: ScoperDeps(
            turn=deps, question="", countries="all", model="pypsa-eur"
        ),
    ),
    "policy_researcher": SubagentSpec(
        name="policy_researcher",
        agent=policy_agent,
        instructions=POLICY_INSTRUCTIONS,
        source="src/agent/context/agents/policy_researcher.md",
        tools_source="src/agent/policy_researcher.py",
        stub_deps=lambda deps: PolicyDeps(turn=deps, question="", countries="all"),
    ),
    "diagnostician": SubagentSpec(
        name="diagnostician",
        agent=diagnostician_agent,
        instructions=DIAGNOSTICIAN_INSTRUCTIONS,
        source="src/agent/context/agents/diagnostician.md",
        tools_source="src/agent/diagnostician.py",
        stub_deps=lambda deps: DiagnosticianDeps(turn=deps, run_id=""),
    ),
    "results_analyst": SubagentSpec(
        name="results_analyst",
        agent=results_agent,
        instructions=RESULTS_INSTRUCTIONS,
        source="src/agent/context/agents/results_analyst.md",
        tools_source="src/agent/results_analyst.py",
        stub_deps=lambda deps: ResultsDeps(turn=deps, run_id="", primary=None),
    ),
    "network_analyst": SubagentSpec(
        name="network_analyst",
        agent=network_agent,
        instructions=NETWORK_INSTRUCTIONS,
        source="src/agent/context/agents/network_analyst.md",
        tools_source="src/agent/network_analyst.py",
        stub_deps=lambda deps: NetworkDeps(turn=deps, network_ids=[], request=None),
    ),
    "runner": SubagentSpec(
        name="runner",
        agent=runner_agent,
        instructions=RUNNER_INSTRUCTIONS,
        source="src/agent/context/agents/runner.md",
        tools_source="src/agent/runner.py",
        stub_deps=lambda deps: RunnerDeps(turn=deps, brief=""),
    ),
    "assumptions_planner": SubagentSpec(
        name="assumptions_planner",
        agent=planner_agent,
        instructions=PLANNER_INSTRUCTIONS,
        source="src/agent/context/agents/assumptions_planner.md",
        tools_source="src/agent/assumptions_planner.py",
        stub_deps=lambda deps: PlannerDeps(
            turn=deps, horizons=[], catalogue=[], default_plan={}
        ),
    ),
}
