"""Visibility matrix for the agents' toolsets: Bob's, and the study's three
own (artifact, check, bundle).

A toolset shows only for an agent whose `agents/*.md` config names it
(`agent.tools._visible`), and each tool's own prepare hook narrows it
further (a project, exec, the stage; the bundle tool also on the stage being
past scoping). This file is the one place asserting the full Bob-vs-study
matrix instead of scattering it across the per-tool test files.
"""

from typing import Any

import httpx
import pytest

from agent.deps import TurnDeps
from agent_contract.schemas import ExecConfig, KnowledgeConfig, ProjectDirInfo
from tests.helpers.agent import tool_names as _tool_names

PROJECT_ID = "11111111-1111-1111-1111-111111111111"

STUDY_TOOLS = {
    "read_artifact",
    "write_artifact",
    "edit_artifact",
    "check_specs",
    "submit_bundle",
}

REPORT_TOOLS = {"read_report", "save_report", "edit_report"}
ALWAYS_ON_TOOLS = {
    "list_networks",
    "clone_workflow",
    "list_workflow_configs",
} | REPORT_TOOLS


@pytest.fixture
def project() -> ProjectDirInfo:
    return ProjectDirInfo(
        project_id=PROJECT_ID,
        workflow_url="http://repo",
        workdir=f"/nonexistent/projects/{PROJECT_ID}",
        stage="pre-bundle",
    )


@pytest.fixture
async def http():
    async with httpx.AsyncClient() as client:
        yield client


BOB_FLOOR = {
    "list_networks",
    "load_skill",
    "read_report",
    "save_report",
    "edit_report",
}
BOB_DISPATCHES = {"scope_question", "research_policy"}
BOB_PROJECT_TOOLS = {
    "list_workflow_configs",
    "clone_workflow",
    "workflow_status",
    "monitor",
    "query_network",
    "statistics",
    "plot_network",
}
NEVER_BOBS = STUDY_TOOLS | {
    # The report page's plot registry: a chart Bob would draw himself, past
    # the analyst and the figure templates.
    "list_plots",
    "render_plot",
    "diagnose_run",
    "promote_network",
    "attach_figure",
    "show_assumptions",
    "compile_bundle",
}


async def tool_names(deps: TurnDeps, *, skills: Any = None) -> set[str]:
    """The visible tools, asserting no findings block tool is ever offered."""
    names = await _tool_names(deps, skills=skills)
    assert not {n for n in names if n.endswith(("_finding", "_findings"))}
    return names


def _exec() -> ExecConfig:
    return ExecConfig(
        python="python3",
        timeout=30,
        output_cap=4096,
        default_repo_url="x",
        dryrun_timeout=300,
        report_run_timeout=600,
    )


async def test_bob_without_a_project_carries_the_floor(http: httpx.AsyncClient) -> None:
    """Bob's floor: the networks listing and the way into the study; the
    scoper's dispatches once the turn carries a knowledge config."""
    deps = TurnDeps(app_base_url="http://app:8000", turn_token="tok", http=http)
    assert await tool_names(deps, skills=()) == BOB_FLOOR

    deps.knowledge = KnowledgeConfig(root="/nonexistent")
    assert await tool_names(deps, skills=()) == BOB_FLOOR | BOB_DISPATCHES


async def test_bob_with_a_project_gets_the_analyst_and_workspace_tools(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    """A project, no exec, any stage gets the network analyst and the clone
    tools, nothing that reads the checkout or a run."""
    deps = TurnDeps(
        app_base_url="http://app:8000", turn_token="tok", http=http, project=project
    )

    names = await tool_names(deps, skills=())

    assert names == BOB_FLOOR | BOB_PROJECT_TOOLS
    assert "read_file" not in names
    assert "analyse_results" not in names


@pytest.mark.parametrize(
    ("stage", "exec_on", "expected"),
    [
        ("scoping", True, {"read_file"}),
        ("post-oracle", False, {"analyse_results"}),
        ("post-oracle", True, {"read_file", "analyse_results"}),
    ],
)
async def test_bob_reads_the_checkout_with_exec_and_analyses_results_at_post_oracle(
    project: ProjectDirInfo,
    http: httpx.AsyncClient,
    stage: str,
    exec_on: bool,  # noqa: FBT001 a parametrized case
    expected: set[str],
) -> None:
    project.stage = stage  # type: ignore[assignment]
    deps = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        project=project,
        exec_config=_exec() if exec_on else None,
    )

    names = await tool_names(deps, skills=())

    assert names == BOB_FLOOR | BOB_PROJECT_TOOLS | expected


async def test_bob_never_sees_the_study_or_diagnosis_tools(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    """At his widest, Bob has neither the study's tools nor the diagnostician:
    a fix he could not submit."""
    project.stage = "post-oracle"
    deps = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        project=project,
        exec_config=_exec(),
        knowledge=KnowledgeConfig(root="/nonexistent"),
    )

    names = await tool_names(deps, skills=())

    assert names.isdisjoint(NEVER_BOBS)
    assert "analyse_results" in names


async def test_study_tools_hidden_in_bobs_turn(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    """Bob's turn (no active agent), even with a project: none of the study
    tools show up."""
    deps = TurnDeps(
        app_base_url="http://app:8000", turn_token="tok", http=http, project=project
    )

    names = await tool_names(deps)

    assert names & STUDY_TOOLS == set()
    assert ALWAYS_ON_TOOLS <= names


async def test_study_tools_present_when_study_active(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    """the study skill exposes every study tool alongside the always-on ones."""
    deps = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        project=project,
        skills={"study"},
    )

    names = await tool_names(deps)

    assert STUDY_TOOLS <= names
    assert ALWAYS_ON_TOOLS <= names


async def test_report_tools_present_when_playground_active(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    """the report tools are Bob's core toolset, so a playground turn has them."""
    deps = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        project=project,
        skills={"playground"},
    )

    names = await tool_names(deps)

    assert REPORT_TOOLS <= names


def test_a_tool_refusal_gets_a_few_retries_before_the_turn_fails() -> None:
    """A tool without its own `retries` falls back to the agent's, so a
    ModelRetry refusal (show_assumptions with no charted data) is corrected
    a few times instead of failing the turn on its second raise."""
    from agent.tools import TOOL_RETRIES, agent

    assert TOOL_RETRIES >= 3
    assert agent._max_tool_retries == TOOL_RETRIES
