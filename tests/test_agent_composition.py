"""Instructions composed from the context tree, and the one `_visible` gate.

Moved and adapted from the retired `test_agent_interview.py` (the line
budget and tool-mention lint, now measured against the tree instead of the
CONSULTANT/STUDY string constants) and `test_agent_skill_gating.py` (the
study-toolset visibility matrix, now keyed on the loaded skills).
"""

import re
from pathlib import Path

import httpx
import pytest
from pydantic_ai.models.function import AgentInfo, FunctionModel

from agent_contract.schemas import (
    AppConfig,
    BackendInfo,
    ExecConfig,
    KnowledgeConfig,
    ModelConfig,
    ProjectDirInfo,
    TurnRequest,
)
from agent_contract.skills import LOAD_TOOL_NAME
from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.loop import turn_events
from pypsa_app.backend.agent.skill_tools import toolsets_in_effect
from pypsa_app.backend.agent.subagents import REGISTRY, toolset_tool_names
from pypsa_app.backend.agent.tools import (
    TOOLSETS,
    agent,
    agent_instructions,
    project_instructions,
    skill_instructions,
)
from tests.helpers.agent import run_context, study_sections, tool_names

FIXTURE_KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"

STUDY_TOOLS = {
    "read_artifact",
    "write_artifact",
    "edit_artifact",
    "check_artifacts",
    "submit_bundle",
}

# One always-visible tool per always-on toolset (core, knowledge, policy,
# chart), each needing whatever capability its own gate
# demands (a project, an exec config, a knowledge config), never the study
# agent.
ALWAYS_ON_TOOLS = {
    "list_networks",
    "list_topics",
    "get_policy_coverage",
    "list_chart_sources",
    "create_chart",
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
        stage="post-oracle",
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


def _full_request(skills: list[str] | None = None) -> TurnRequest:
    """A local-mode turn with project, exec and knowledge active, widest toolset."""
    return TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt="hello",
        skills=skills or [],
        local_mode=True,
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5",
                api_key="k",
                base_url="https://api.anthropic.com/v1/",
            )
        },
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
            stage="post-oracle",
        ),
        knowledge=KnowledgeConfig(root=str(FIXTURE_KNOWLEDGE_ROOT), model="pypsa-eur"),
    )


async def _registered_tool_names(skills: list[str] | None = None) -> set[str]:
    captured: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        captured.append(info)
        yield "ok"

    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_full_request(skills))]

    assert captured, "the model was never called"
    return {tool.name for tool in captured[0].function_tools}


# --- instructions composition ------------------------------------------------


def test_default_agent_instructions_start_with_system_and_list_skills(
    http: httpx.AsyncClient,
) -> None:
    deps = TurnDeps(app_base_url="http://app:8000", turn_token="tok", http=http)

    text = agent_instructions(run_context(deps))

    assert text.startswith(TREE.system)
    assert TREE.render("skill-catalog") in text
    assert f"- study: {TREE.skill('study').description}" in text
    assert "Agents the user can switch to" not in text


def test_catalog_marks_an_invoked_skill_and_only_that_one(
    http: httpx.AsyncClient,
) -> None:
    desc = TREE.skill("study").description
    plain = TurnDeps(app_base_url="http://app:8000", turn_token="tok", http=http)
    invoked = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        skills={"study"},
        invoked_skills=frozenset({"study"}),
    )

    plain_text = agent_instructions(run_context(plain))
    invoked_text = agent_instructions(run_context(invoked))

    assert f"- study: {desc}" in plain_text
    assert "- study [invoked by the user]" not in plain_text
    assert f"- study [invoked by the user]: {desc}" in invoked_text
    assert (
        invoked_text.replace("- study [invoked by the user]:", "- study:") == plain_text
    )


def test_catalog_without_invocation_is_byte_identical_to_the_unmarked_listing(
    http: httpx.AsyncClient,
) -> None:
    deps = TurnDeps(
        app_base_url="http://app:8000", turn_token="tok", http=http, skills={"study"}
    )
    expected = f"{TREE.prompt(TREE.default)}\n" + "\n".join(
        [TREE.render("skill-catalog")]
        + [f"- {s.name}: {s.description}" for s in TREE.skills]
    )
    assert agent_instructions(run_context(deps)) == expected


async def test_user_invocation_leaves_toolsets_and_bodies_unchanged(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    def make(invoked: frozenset[str]) -> TurnDeps:
        return TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            project=project,
            skills={"study"},
            invoked_skills=invoked,
        )

    loaded, invoked = make(frozenset()), make(frozenset({"study"}))
    assert toolsets_in_effect(loaded) == toolsets_in_effect(invoked)
    assert skill_instructions(run_context(loaded)) == skill_instructions(
        run_context(invoked)
    )
    assert await tool_names(loaded) == await tool_names(invoked)


def test_skill_instructions_carry_only_loaded_bodies(
    http: httpx.AsyncClient,
) -> None:
    deps = TurnDeps(app_base_url="http://app:8000", turn_token="tok", http=http)
    assert skill_instructions(run_context(deps)) == ""
    deps.skills.add("study")
    assert skill_instructions(run_context(deps)) == TREE.skill("study").body.rstrip(
        "\n"
    )


async def test_study_body_follows_the_project_block_in_a_real_turn(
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
        skills=["study"],
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5",
                api_key="k",
                base_url="https://api.anthropic.com/v1/",
            )
        },
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
        project=project,
    )
    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(request)]

    instructions = received[0][-1].instructions
    assert instructions is not None
    root_idx = instructions.index(TREE.system)
    study_idx = instructions.index(TREE.skill("study").body.strip())
    project_idx = instructions.index("This session works in")
    assert root_idx < project_idx < study_idx


async def test_golden_skill_catalog_has_one_blank_line() -> None:
    """Golden text over a real turn: the primary's body and the skill catalog
    read as two paragraphs, with exactly one blank line between them.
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
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5",
                api_key="k",
                base_url="https://api.anthropic.com/v1/",
            )
        },
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
    )
    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(request)]

    instructions = received[0][-1].instructions
    assert instructions is not None
    last_sentence = TREE.default.body.rstrip("\n").splitlines()[-1]
    catalog_head = TREE.render("skill-catalog")
    assert f"{last_sentence}\n\n{catalog_head}" in instructions
    assert f"{last_sentence}\n\n\n" not in instructions


async def test_study_golden_exec_chart_join_has_one_blank_line(
    project: ProjectDirInfo, exec_config: ExecConfig
) -> None:
    """Golden text over a real turn. The exec-workflow fragment and the
    chart-guide fragment must read as two paragraphs, not one paragraph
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
        skills=["study"],
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5",
                api_key="k",
                base_url="https://api.anthropic.com/v1/",
            )
        },
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
        project=project,
        exec=exec_config,
    )
    with agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(request)]

    instructions = received[0][-1].instructions
    assert instructions is not None
    exec_workflow_last_line = TREE.render("exec-workflow").splitlines()[-1]
    chart_guide_first_line = TREE.render("chart-guide").splitlines()[0]
    boundary = f"{exec_workflow_last_line}\n\n{chart_guide_first_line}"
    assert boundary in instructions
    assert f"{exec_workflow_last_line}\n\n\n" not in instructions
    analysis_last_line = TREE.render("analysis-exec").splitlines()[-1]
    exec_workflow_first_line = TREE.render("exec-workflow").splitlines()[0]
    assert f"{analysis_last_line}\n\n{exec_workflow_first_line}" in instructions


# --- tool visibility ----------------------------------------------------------


async def test_study_tools_hidden_until_the_study_skill_is_loaded(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    bare_deps = TurnDeps(
        app_base_url="http://app:8000", turn_token="tok", http=http, project=project
    )
    study_deps = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        project=project,
        skills={"study"},
    )

    bare_names = await tool_names(bare_deps)
    study_names = await tool_names(study_deps)

    assert bare_names & STUDY_TOOLS == set()
    assert STUDY_TOOLS <= study_names


async def test_always_on_toolsets_visible_with_and_without_the_study_skill() -> None:
    bare_names = await _registered_tool_names()
    study_names = await _registered_tool_names(["study"])

    assert ALWAYS_ON_TOOLS <= bare_names
    assert ALWAYS_ON_TOOLS <= study_names


async def test_no_registered_tool_is_named_baseline() -> None:
    study_names = await _registered_tool_names(["study"])

    assert not {n for n in study_names if "baseline" in n}


async def test_registered_tool_names_are_pinned() -> None:
    names = await _registered_tool_names(["study"])

    assert names == {
        # core
        "cancel_run",
        "clone_workflow",
        "delegate",
        "edit_file",
        "edit_report",
        "get_run_status",
        "list_networks",
        "monitor",
        "read_file",
        "read_report",
        "run_config",
        "run_python",
        "run_shell",
        "save_report",
        "snakemake",
        "write_file",
        # knowledge
        "get_carrier",
        "get_data_quality",
        "get_method",
        "get_topic_card",
        "list_carriers",
        "list_topics",
        # policy
        "get_policy_coverage",
        "query_policy",
        # chart
        "create_chart",
        "list_chart_sources",
        # runs
        "add_backend",
        # artifact
        "edit_artifact",
        "read_artifact",
        "write_artifact",
        # bundle
        "close_study",
        "submit_bundle",
        # check
        "check_artifacts",
        LOAD_TOOL_NAME,
    }
    assert not names & {"statistics", "query_network", "list_workflow_configs"}


def test_promote_network_is_in_no_toolset() -> None:
    for name, toolset in TOOLSETS.items():
        assert "promote_network" not in toolset_tool_names(toolset), name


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


def test_exec_disabled_chart_guide_join_has_one_blank_line(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    deps = TurnDeps(
        app_base_url="http://app:8000", turn_token="tok", http=http, project=project
    )

    text = project_instructions(run_context(deps))

    disabled_last_line = TREE.render("exec-disabled").splitlines()[-1]
    chart_guide_first_line = TREE.render("chart-guide").splitlines()[0]
    assert f"{disabled_last_line}\n\n{chart_guide_first_line}" in text
    assert f"{disabled_last_line}\n\n\n" not in text


def test_exec_on_appends_the_workflow_guidance_and_chart_guide(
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
    assert TREE.render("chart-guide") in text
    assert TREE.render("exec-disabled") not in text
    assert "cancel_run" in text
    assert "run_in_progress" in text
    assert "a second read" in TREE.system


def test_exec_on_project_turn_teaches_exec_analysis(
    project: ProjectDirInfo, exec_config: ExecConfig, http: httpx.AsyncClient
) -> None:
    deps = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        project=project,
        exec_config=exec_config,
    )

    text = " ".join(project_instructions(run_context(deps)).split())

    assert " ".join(TREE.render("analysis-exec").split()) in text
    assert 'pypsa.Network("' in text
    assert "clone_workflow" in text
    assert "n.statistics" in text


def test_exec_off_project_turn_carries_only_the_exec_disabled_guidance(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    deps = TurnDeps(
        app_base_url="http://app:8000", turn_token="tok", http=http, project=project
    )

    text = " ".join(project_instructions(run_context(deps)).split())

    assert " ".join(TREE.render("exec-disabled").split()) in text
    assert TREE.render("analysis-exec") not in text
    assert "analysis needs code execution" in text.lower()
    assert "charts still work" in text


@pytest.mark.parametrize("with_exec", [False, True])
def test_no_project_turn_carries_neither_analysis_fragment(
    exec_config: ExecConfig, http: httpx.AsyncClient, *, with_exec: bool
) -> None:
    deps = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        exec_config=exec_config if with_exec else None,
    )

    assert project_instructions(run_context(deps)) == ""


def test_system_no_longer_steers_analysis_tools() -> None:
    assert "call `statistics`" not in TREE.system
    assert "network_metadata" not in TREE.system
    assert "run_python" not in TREE.system


def test_analysis_notice_joins_the_workflow_notice_with_one_blank_line(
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

    last_line = TREE.render("analysis-exec").splitlines()[-1]
    first_line = TREE.render("exec-workflow").splitlines()[0]
    assert f"{last_line}\n\n{first_line}" in text
    assert f"{last_line}\n\n\n" not in text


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
    from pypsa_app.backend.agent.tools import monitor_notice

    deps = TurnDeps(app_base_url="http://app:8000", turn_token="tok", http=http)
    deps.halt = "monitor mon-1 armed on run a.yaml"

    text = monitor_notice(deps)

    assert text == TREE.render("halt", reason=deps.halt)
    assert "monitor mon-1 armed on run a.yaml" in text


# --- drift lints --------------------------------------------------------------


async def test_every_tool_mention_is_a_registered_tool_name() -> None:
    """A backticked tool name drifting from tools.py breaks this test."""
    mentioned = _backticked_tool_mentions(TREE.system)
    mentioned |= _backticked_tool_mentions(TREE.default.body)
    for skill in TREE.skills:
        mentioned |= _backticked_tool_mentions(skill.body)
    for fragment in TREE.fragments.values():
        mentioned |= _backticked_tool_mentions(fragment)

    assert mentioned, "expected at least one backticked tool mention"
    registered = await _registered_tool_names(["study"])
    skill_names = {skill.name for skill in TREE.skills}
    assert mentioned - skill_names <= registered, mentioned - skill_names - registered


async def test_every_subagent_tool_mention_is_in_its_own_toolset() -> None:
    """A subagent body naming a primary tool it does not hold is a prompt bug."""
    primary = await _registered_tool_names(["study"])
    for config in TREE.subagents():
        toolsets = REGISTRY[config.name].agent.toolsets
        held = set().union(*(toolset_tool_names(t) for t in toolsets))
        named = _backticked_tool_mentions(config.body) & (primary | held)
        assert named & held, config.name
        assert named <= held, (config.name, named - held)


# --- stage-gated tools and the stage line ---------------------------------------

STAGES = ("scoping", "pre-bundle", "post-oracle")


def _stage_deps(
    http: httpx.AsyncClient,
    project: ProjectDirInfo,
    exec_config: ExecConfig | None,
    *,
    stage: str | None,
    study: bool = True,
) -> TurnDeps:
    return TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        project=project.model_copy(update={"stage": stage}),
        exec_config=exec_config,
        skills={"study"} if study else set(),
    )


@pytest.mark.parametrize("stage", STAGES)
async def test_submit_bundle_shows_from_pre_bundle_on(
    stage: str,
    project: ProjectDirInfo,
    exec_config: ExecConfig,
    http: httpx.AsyncClient,
) -> None:
    names = await tool_names(_stage_deps(http, project, exec_config, stage=stage))

    assert ("submit_bundle" in names) is (stage != "scoping")


@pytest.mark.parametrize("stage", STAGES)
async def test_results_tools_wait_for_post_oracle_under_the_study(
    stage: str,
    project: ProjectDirInfo,
    exec_config: ExecConfig,
    http: httpx.AsyncClient,
) -> None:
    names = await tool_names(_stage_deps(http, project, exec_config, stage=stage))

    shown = stage == "post-oracle"
    assert ("close_study" in names) is shown
    assert {"list_chart_sources", "create_chart"} <= names


@pytest.mark.parametrize("stage", STAGES)
async def test_results_tools_show_without_the_study_at_any_stage(
    stage: str,
    project: ProjectDirInfo,
    exec_config: ExecConfig,
    http: httpx.AsyncClient,
) -> None:
    deps = _stage_deps(http, project, exec_config, stage=stage, study=False)

    names = await tool_names(deps)

    assert "close_study" not in names


async def test_results_tools_stay_hidden_with_exec_off(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    for study in (True, False):
        deps = _stage_deps(http, project, None, stage="post-oracle", study=study)
        names = await tool_names(deps)
        assert "close_study" not in names


def test_stage_line_shows_with_study_and_stage(
    project: ProjectDirInfo, exec_config: ExecConfig, http: httpx.AsyncClient
) -> None:
    deps = _stage_deps(http, project, exec_config, stage="pre-bundle")

    text = project_instructions(run_context(deps))

    assert TREE.render("study-stage", stage="pre-bundle") in text


def test_stage_line_absent_without_study_or_stage(
    project: ProjectDirInfo, exec_config: ExecConfig, http: httpx.AsyncClient
) -> None:
    no_study = _stage_deps(http, project, exec_config, stage="scoping", study=False)
    no_stage = _stage_deps(http, project, exec_config, stage=None)

    for deps in (no_study, no_stage):
        assert "This study is at the" not in project_instructions(run_context(deps))


@pytest.mark.parametrize(
    ("heading", "stage"),
    [
        ("## Scoping", "scoping"),
        ("## Pre-bundle", "pre-bundle"),
        ("## Post-oracle", "post-oracle"),
    ],
)
async def test_each_study_section_names_only_tools_callable_at_its_stage(
    heading: str,
    stage: str,
    project: ProjectDirInfo,
    exec_config: ExecConfig,
    http: httpx.AsyncClient,
) -> None:
    """The callable set is whatever the gates show at that stage, never a list."""
    section = study_sections(TREE.skill("study").body)[heading]
    deps = _stage_deps(http, project, exec_config, stage=stage)
    deps.knowledge = KnowledgeConfig(
        root=str(FIXTURE_KNOWLEDGE_ROOT), model="pypsa-eur"
    )
    skill_names = {skill.name for skill in TREE.skills}

    mentioned = _backticked_tool_mentions(section) - skill_names

    assert mentioned
    assert mentioned <= await tool_names(deps), mentioned - await tool_names(deps)
