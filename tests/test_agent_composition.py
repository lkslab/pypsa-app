"""Instructions composed from the context tree, and the one `_visible` gate.

Moved and adapted from the retired `test_agent_interview.py` (the line
budget and tool-mention lint, now measured against the tree instead of the
CONSULTANT/STUDY string constants) and `test_agent_skill_gating.py` (the
study-toolset visibility matrix, now keyed on `active_agent` instead of a
skill flag).
"""

import re
from pathlib import Path

import httpx
import pytest
from pydantic_ai.models.function import AgentInfo, FunctionModel

from agent.context import TREE
from agent.deps import TurnDeps
from agent.loop import turn_events
from agent.schemas import (
    AppConfig,
    BackendInfo,
    ExecConfig,
    KnowledgeConfig,
    ModelConfig,
    ProjectDirInfo,
    TurnRequest,
)
from agent.subagents import REGISTRY, toolset_tool_names
from agent.tools import agent, agent_instructions, project_instructions
from tests.helpers.agent import run_context, tool_names

FIXTURE_KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"

STUDY_TOOLS = {
    "read_artifact",
    "write_artifact",
    "edit_artifact",
    "check_artifacts",
    "submit_bundle",
    "list_baseline_variants",
    "ensure_baseline",
    "get_baseline",
}

# One always-visible tool per always-on toolset (core, knowledge, policy,
# plot, figure), each needing whatever capability its own gate
# demands (a project, an exec config, a knowledge config), never the study
# agent.
ALWAYS_ON_TOOLS = {
    "list_networks",
    "list_topics",
    "get_policy_coverage",
    "list_plots",
    "attach_figure",
}

# A bare identifier, or a call on one, is a plausible tool mention. Anything
# else backticked (file names, anchors, markdown syntax) carries a dot,
# slash, space or bracket and never matches this.
_TOOL_MENTION_RE = re.compile(r"`([a-z_][a-z0-9_]*)(?:\([^`]*\))?`")


def _backticked_tool_mentions(text: str) -> set[str]:
    return set(_TOOL_MENTION_RE.findall(text))


@pytest.fixture
def project() -> ProjectDirInfo:
    return ProjectDirInfo(
        project_id=PROJECT_ID,
        workflow_url="http://repo",
        workdir=f"/nonexistent/projects/{PROJECT_ID}",
    )


@pytest.fixture
def exec_config() -> ExecConfig:
    return ExecConfig(
        python="python3",
        timeout=30,
        output_cap=4096,
        default_repo_url="http://repo",
        dryrun_timeout=300,
        report_run_timeout=600,
    )


@pytest.fixture
async def http():
    async with httpx.AsyncClient() as client:
        yield client


def _full_request(active_agent: str | None = "study") -> TurnRequest:
    """A turn with a project, exec and knowledge all active, widest toolset."""
    return TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt="hello",
        active_agent=active_agent,
        model=ModelConfig(
            model="claude-sonnet-4-5",
            api_key="k",
            base_url="https://api.anthropic.com/v1/",
        ),
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
        exec=ExecConfig(
            python="python3",
            timeout=30,
            output_cap=4096,
            default_repo_url="http://repo",
            dryrun_timeout=300,
            report_run_timeout=600,
        ),
        project=ProjectDirInfo(
            project_id=PROJECT_ID,
            workflow_url="http://repo",
            workdir=f"/nonexistent/projects/{PROJECT_ID}",
        ),
        knowledge=KnowledgeConfig(root=str(FIXTURE_KNOWLEDGE_ROOT)),
    )


async def _registered_tool_names(active_agent: str | None = "study") -> set[str]:
    captured: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        captured.append(info)
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_full_request(active_agent))]

    assert captured, "the model was never called"
    return {tool.name for tool in captured[0].function_tools}


# --- instructions composition ------------------------------------------------


def test_default_agent_instructions_start_with_system_and_list_switch_options(
    http: httpx.AsyncClient,
) -> None:
    deps = TurnDeps(app_base_url="http://app:8000", turn_token="tok", http=http)

    text = agent_instructions(run_context(deps))

    assert text.startswith(TREE.system)
    assert "Agents the user can switch to:" in text
    assert "- consultant:" in text
    assert "- study:" in text


def test_study_agent_instructions_carry_the_study_body_after_the_root(
    http: httpx.AsyncClient,
) -> None:
    deps = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        active_agent="study",
    )
    study = TREE.agents["study"]

    text = agent_instructions(run_context(deps))

    assert text.startswith(f"{TREE.system}\n{study.body}")


async def test_study_body_precedes_the_project_block_in_a_real_turn(
    project: ProjectDirInfo,
) -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt="hi",
        active_agent="study",
        model=ModelConfig(
            model="claude-sonnet-4-5",
            api_key="k",
            base_url="https://api.anthropic.com/v1/",
        ),
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
        project=project,
    )
    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(request)]

    instructions = received[0][-1].instructions
    assert instructions is not None
    root_idx = instructions.index(TREE.system)
    study_idx = instructions.index(TREE.agents["study"].body)
    project_idx = instructions.index("This session works in")
    assert root_idx < study_idx < project_idx


async def test_consultant_golden_switch_list_has_one_blank_line() -> None:
    """Golden text over a real turn. The default consultant carries an empty
    body (its whole prose lives in SYSTEM.md), so `ContextTree.prompt` must
    collapse to the system prose alone rather than leave a stray blank line
    before the switch list.
    """
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt="hi",
        model=ModelConfig(
            model="claude-sonnet-4-5",
            api_key="k",
            base_url="https://api.anthropic.com/v1/",
        ),
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
    )
    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(request)]

    instructions = received[0][-1].instructions
    assert instructions is not None
    last_sentence = TREE.system.rstrip("\n").splitlines()[-1]
    assert f"{last_sentence}\n\nAgents the user can switch to:" in instructions
    assert f"{last_sentence}\n\n\n" not in instructions


async def test_study_golden_exec_figure_join_has_one_blank_line(
    project: ProjectDirInfo, exec_config: ExecConfig
) -> None:
    """Golden text over a real turn. The exec-workflow fragment and the
    figure-guide fragment must read as two paragraphs, not one paragraph
    running the two together.
    """
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt="hi",
        active_agent="study",
        model=ModelConfig(
            model="claude-sonnet-4-5",
            api_key="k",
            base_url="https://api.anthropic.com/v1/",
        ),
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
        project=project,
        exec=exec_config,
    )
    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(request)]

    instructions = received[0][-1].instructions
    assert instructions is not None
    exec_workflow_last_line = TREE.render("exec-workflow").splitlines()[-1]
    figure_guide_first_line = TREE.render("figure-guide").splitlines()[0]
    boundary = f"{exec_workflow_last_line}\n\n{figure_guide_first_line}"
    assert boundary in instructions
    assert f"{exec_workflow_last_line}\n\n\n" not in instructions


# --- tool visibility ----------------------------------------------------------


async def test_study_tools_hidden_for_consultant_and_visible_for_study(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    consultant_deps = TurnDeps(
        app_base_url="http://app:8000", turn_token="tok", http=http, project=project
    )
    study_deps = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        project=project,
        active_agent="study",
    )

    consultant_names = await tool_names(consultant_deps)
    study_names = await tool_names(study_deps)

    assert consultant_names & STUDY_TOOLS == set()
    assert STUDY_TOOLS <= study_names


async def test_always_on_toolsets_visible_for_both_consultant_and_study() -> None:
    consultant_names = await _registered_tool_names(active_agent=None)
    study_names = await _registered_tool_names(active_agent="study")

    assert ALWAYS_ON_TOOLS <= consultant_names
    assert ALWAYS_ON_TOOLS <= study_names


# --- project sentence, exec-off, halt ----------------------------------------


def test_project_sentence_renders_root_and_workflow_checkout(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    deps = TurnDeps(
        app_base_url="http://app:8000", turn_token="tok", http=http, project=project
    )

    text = project_instructions(run_context(deps))

    assert f"This session works in {project.workdir}" in text
    assert "a checkout of http://repo" in text
    assert TREE.render("empty-directory") in text


def test_project_sentence_renders_no_checkout_without_a_workflow_url(
    http: httpx.AsyncClient,
) -> None:
    project = ProjectDirInfo(project_id=PROJECT_ID, workdir="/nonexistent/x")
    deps = TurnDeps(
        app_base_url="http://app:8000", turn_token="tok", http=http, project=project
    )

    text = project_instructions(run_context(deps))

    assert "an empty project directory" in text


def test_exec_off_appends_the_exec_disabled_fragment(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    deps = TurnDeps(
        app_base_url="http://app:8000", turn_token="tok", http=http, project=project
    )
    assert deps.exec_config is None

    text = project_instructions(run_context(deps))

    assert TREE.render("exec-disabled") in text


def test_exec_on_appends_the_workflow_guidance_and_figure_guide(
    project: ProjectDirInfo, exec_config: ExecConfig, http: httpx.AsyncClient
) -> None:
    deps = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        project=project,
        exec_config=exec_config,
    )

    text = project_instructions(run_context(deps))

    assert TREE.render("exec-workflow") in text
    assert TREE.render("figure-guide") in text
    assert TREE.render("exec-disabled") not in text


_LOCAL = BackendInfo(name="local", type="local", default=True)
_ZECM = BackendInfo(name="zecm", type="slurm-ssh", default=False)


def test_backends_fragment_lists_each_backend_and_marks_the_default(
    project: ProjectDirInfo, exec_config: ExecConfig, http: httpx.AsyncClient
) -> None:
    deps = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        project=project,
        exec_config=exec_config,
        backends=[_LOCAL, _ZECM],
    )

    text = project_instructions(run_context(deps))

    assert "- local (local, default)\n- zecm (slurm-ssh)" in text
    assert TREE.render("backends-default", name="local") in text


def test_backends_fragment_without_a_default_says_to_always_pass_one(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    deps = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        project=project,
        backends=[
            BackendInfo(name="one", type="slurm-ssh", default=False),
            BackendInfo(name="two", type="slurm-ssh", default=False),
        ],
    )

    text = project_instructions(run_context(deps))

    assert TREE.render("backends-no-default") in text
    assert "- one (slurm-ssh)\n- two (slurm-ssh)" in text


def test_backends_fragment_renders_with_exec_off(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    deps = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        project=project,
        backends=[_LOCAL, _ZECM],
    )

    text = project_instructions(run_context(deps))

    assert "- zecm (slurm-ssh)" in text
    assert TREE.render("exec-disabled") in text


@pytest.mark.parametrize("backends", [[], [_LOCAL]])
def test_backends_fragment_absent_without_a_choice(
    backends: list[BackendInfo], project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    deps = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        project=project,
        backends=backends,
    )

    text = project_instructions(run_context(deps))

    assert "compute backends" not in text


def test_no_project_yields_no_project_instructions(http: httpx.AsyncClient) -> None:
    deps = TurnDeps(app_base_url="http://app:8000", turn_token="tok", http=http)

    assert project_instructions(run_context(deps)) == ""


async def test_halt_appends_the_halt_sentence_with_the_reason(
    http: httpx.AsyncClient,
) -> None:
    from agent.tools import monitor_notice

    deps = TurnDeps(app_base_url="http://app:8000", turn_token="tok", http=http)
    deps.halt = "monitor mon-1 armed on run a.yaml"

    text = monitor_notice(deps)

    assert text == TREE.render("halt", reason=deps.halt)
    assert "monitor mon-1 armed on run a.yaml" in text


# --- drift lints --------------------------------------------------------------


async def test_every_tool_mention_is_a_registered_tool_name() -> None:
    """A backticked tool name drifting from tools.py breaks this test."""
    mentioned = _backticked_tool_mentions(TREE.system)
    for spec in TREE.primaries():
        mentioned |= _backticked_tool_mentions(spec.body)
    for fragment in TREE.fragments.values():
        mentioned |= _backticked_tool_mentions(fragment)

    assert mentioned, "expected at least one backticked tool mention"
    registered = await _registered_tool_names()
    assert mentioned <= registered, mentioned - registered


async def test_every_subagent_tool_mention_is_in_its_own_toolset() -> None:
    """A subagent body naming a primary tool it does not hold is a prompt bug."""
    primary = await _registered_tool_names()
    for config in TREE.subagents():
        toolsets = REGISTRY[config.name].agent.toolsets
        held = set().union(*(toolset_tool_names(t) for t in toolsets))
        named = _backticked_tool_mentions(config.body) & (primary | held)
        assert named & held, config.name
        assert named <= held, (config.name, named - held)
