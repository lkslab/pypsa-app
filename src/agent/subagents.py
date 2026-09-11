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
from agent.diagnostician import (
    DIAGNOSTICIAN_INSTRUCTIONS,
    DiagnosticianDeps,
    diagnostician_agent,
)
from agent.plotter import PLOTTER_INSTRUCTIONS, PlotterDeps, plotter_agent
from agent.policy_researcher import POLICY_INSTRUCTIONS, PolicyDeps, policy_agent
from agent.report_writer import (
    REPORT_WRITER_INSTRUCTIONS,
    ReportWriterDeps,
    report_agent,
)
from agent.results_analyst import RESULTS_INSTRUCTIONS, ResultsDeps, results_agent
from agent.scoper import SCOPER_INSTRUCTIONS, ScoperDeps, scoper_agent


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
    "scoper": SubagentSpec(
        name="scoper",
        agent=scoper_agent,
        instructions=SCOPER_INSTRUCTIONS,
        source="src/agent/scoper.py",
        stub_deps=lambda deps: ScoperDeps(
            turn=deps, question="", country="", model="pypsa-eur"
        ),
    ),
    "policy_researcher": SubagentSpec(
        name="policy_researcher",
        agent=policy_agent,
        instructions=POLICY_INSTRUCTIONS,
        source="src/agent/policy_researcher.py",
        stub_deps=lambda deps: PolicyDeps(turn=deps, question="", country=""),
    ),
    "diagnostician": SubagentSpec(
        name="diagnostician",
        agent=diagnostician_agent,
        instructions=DIAGNOSTICIAN_INSTRUCTIONS,
        source="src/agent/diagnostician.py",
        stub_deps=lambda deps: DiagnosticianDeps(turn=deps, run_id=""),
    ),
    "results_analyst": SubagentSpec(
        name="results_analyst",
        agent=results_agent,
        instructions=RESULTS_INSTRUCTIONS,
        source="src/agent/results_analyst.py",
        stub_deps=lambda deps: ResultsDeps(turn=deps, run_ids=[], primary=""),
    ),
    "report_writer": SubagentSpec(
        name="report_writer",
        agent=report_agent,
        instructions=REPORT_WRITER_INSTRUCTIONS,
        source="src/agent/report_writer.py",
        stub_deps=lambda deps: ReportWriterDeps(turn=deps, brief=""),
    ),
    "plotter": SubagentSpec(
        name="plotter",
        agent=plotter_agent,
        instructions=PLOTTER_INSTRUCTIONS,
        source="src/agent/plotter.py",
        stub_deps=lambda deps: PlotterDeps(turn=deps, sources=[], reference=None),
    ),
}
