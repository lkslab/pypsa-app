"""Instructions composed from the context tree, and the per-family gates."""

import re
from pathlib import Path

import pytest
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pypsa_app.backend.agent.context import TREE
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.instructions import (
    agent_instructions,
    monitor_notice,
    project_instructions,
    skill_instructions,
)
from pypsa_app.backend.agent.primary import FAMILIES
from pypsa_app.backend.agent.subagents import REGISTRY, toolset_tool_names
from pypsa_app.backend.schemas.agent import LOAD_TOOL_NAME
from pypsa_app.backend.schemas.exec import ExecConfig
from pypsa_app.backend.schemas.turn import (
    BackendInfo,
    KnowledgeConfig,
    ModelConfig,
    ProjectDirInfo,
)
from pypsa_app.backend.services.agent.turn_input import TurnInput
from tests.helpers.agent import (
    EXEC_CONFIG,
    EXEC_TOOLS,
    bare_deps,
    collect_events,
    local_exec,
    make_turn,
    run_context,
    study_sections,
    tool_description,
    tool_names,
)
from tests.helpers.agent_llm import patch_build_model

FIXTURE_KNOWLEDGE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"

STUDY_TOOLS = {
    "settle_spec",
    "drop_spec",
    "write_bundle",
    "check_study",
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


def _full_request(skills: list[str] | None = None) -> TurnInput:
    """A local-mode turn with project, exec and knowledge active, widest toolset."""
    return make_turn(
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
        exec=EXEC_CONFIG,
        project=ProjectDirInfo(
            project_id=PROJECT_ID,
            workflow_url="http://repo",
            workdir=f"/nonexistent/projects/{PROJECT_ID}",
            stage="post-oracle",
        ),
        knowledge=KnowledgeConfig(root=str(FIXTURE_KNOWLEDGE_ROOT), model="pypsa-eur"),
    )


async def _registered_tool_names(
    monkeypatch: pytest.MonkeyPatch, skills: list[str] | None = None
) -> set[str]:
    captured: list[AgentInfo] = []

    async def stream_model(messages, info: AgentInfo):
        captured.append(info)
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_full_request(skills))

    assert captured, "the model was never called"
    return {tool.name for tool in captured[0].function_tools}


# --- instructions composition ------------------------------------------------


def test_default_agent_instructions_start_with_system_and_list_skills() -> None:
    deps = bare_deps()

    text = agent_instructions(run_context(deps))

    assert text.startswith(TREE.system)
    assert TREE.render("skill-catalog") in text
    assert f"- study: {TREE.skill('study').description}" in text
    assert "Agents the user can switch to" not in text


def test_catalog_marks_an_invoked_skill_and_only_that_one() -> None:
    desc = TREE.skill("study").description
    plain = bare_deps()
    invoked = bare_deps(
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


def test_catalog_without_invocation_is_byte_identical_to_the_unmarked_listing() -> None:
    deps = bare_deps(skills={"study"})
    expected = f"{TREE.prompt(TREE.default)}\n" + "\n".join(
        [TREE.render("skill-catalog")]
        + [f"- {s.name}: {s.description}" for s in TREE.skills]
    )
    assert agent_instructions(run_context(deps)) == expected


async def test_user_invocation_leaves_tools_and_bodies_unchanged(
    project: ProjectDirInfo,
) -> None:
    def make(invoked: frozenset[str]) -> TurnDeps:
        return bare_deps(
            project=project,
            skills={"study"},
            invoked_skills=invoked,
        )

    loaded, invoked = make(frozenset()), make(frozenset({"study"}))
    assert skill_instructions(run_context(loaded)) == skill_instructions(
        run_context(invoked)
    )
    assert await tool_names(loaded) == await tool_names(invoked)


def test_skill_instructions_carry_only_loaded_bodies() -> None:
    deps = bare_deps()
    assert skill_instructions(run_context(deps)) == ""
    deps.skills.add("study")
    assert skill_instructions(run_context(deps)) == TREE.skill("study").body.rstrip(
        "\n"
    )


async def test_study_body_follows_the_project_block_in_a_real_turn(
    monkeypatch: pytest.MonkeyPatch,
    project: ProjectDirInfo,
) -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = make_turn(
        prompt="hi",
        skills=["study"],
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5",
                api_key="k",
                base_url="https://api.anthropic.com/v1/",
            )
        },
        project=project,
    )
    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(request)

    instructions = received[0][-1].instructions
    assert instructions is not None
    root_idx = instructions.index(TREE.system)
    study_idx = instructions.index(TREE.skill("study").body.strip())
    project_idx = instructions.index("This session works in")
    assert root_idx < project_idx < study_idx


async def test_golden_skill_catalog_has_one_blank_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Golden text over a real turn: the primary's body and the skill catalog
    read as two paragraphs, with exactly one blank line between them.
    """
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = make_turn(
        prompt="hi",
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5",
                api_key="k",
                base_url="https://api.anthropic.com/v1/",
            )
        },
    )
    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(request)

    instructions = received[0][-1].instructions
    assert instructions is not None
    last_sentence = TREE.default.body.rstrip("\n").splitlines()[-1]
    catalog_head = TREE.render("skill-catalog")
    assert f"{last_sentence}\n\n{catalog_head}" in instructions
    assert f"{last_sentence}\n\n\n" not in instructions


async def test_study_golden_exec_chart_join_has_one_blank_line(
    monkeypatch: pytest.MonkeyPatch, project: ProjectDirInfo
) -> None:
    """Golden text over a real turn. The exec-workflow fragment and the
    chart-guide fragment must read as two paragraphs, not one paragraph
    running the two together.
    """
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = make_turn(
        prompt="hi",
        skills=["study"],
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5",
                api_key="k",
                base_url="https://api.anthropic.com/v1/",
            )
        },
        project=project,
        exec=EXEC_CONFIG,
    )
    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(request)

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
    project: ProjectDirInfo,
) -> None:
    plain_deps = bare_deps(project=project)
    study_deps = bare_deps(
        project=project,
        skills={"study"},
    )

    bare_names = await tool_names(plain_deps)
    study_names = await tool_names(study_deps)

    assert bare_names & STUDY_TOOLS == set()
    assert STUDY_TOOLS <= study_names


async def test_always_on_toolsets_visible_with_and_without_the_study_skill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bare_names = await _registered_tool_names(monkeypatch)
    study_names = await _registered_tool_names(monkeypatch, ["study"])

    assert ALWAYS_ON_TOOLS <= bare_names
    assert ALWAYS_ON_TOOLS <= study_names


async def test_no_registered_tool_is_named_baseline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    study_names = await _registered_tool_names(monkeypatch, ["study"])

    assert not {n for n in study_names if "baseline" in n}


async def test_registered_tool_names_are_pinned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    names = await _registered_tool_names(monkeypatch, ["study"])

    assert names == {
        # exec
        "edit_file",
        "read_file",
        "run_python",
        "run_shell",
        "snakemake",
        "write_file",
        # runs
        "cancel_run",
        "clone_workflow",
        "get_run_status",
        "monitor",
        "run_config",
        # reports
        "edit_report",
        "read_report",
        "save_report",
        # charts
        "create_chart",
        "list_chart_sources",
        # networks
        "list_networks",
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
        # backends
        "add_backend",
        # study
        "check_study",
        "close_study",
        "drop_spec",
        "settle_spec",
        "submit_bundle",
        "write_bundle",
        # skills
        LOAD_TOOL_NAME,
        # subagents
        "delegate",
    }
    assert not names & {"statistics", "query_network", "list_workflow_configs"}


def test_promote_network_is_in_no_family() -> None:
    for family in FAMILIES:
        assert "promote_network" not in toolset_tool_names(family.toolset), family


# --- project sentence, exec-off, halt ----------------------------------------


def test_project_sentence_renders_root_and_workflow_checkout(
    project: ProjectDirInfo,
) -> None:
    deps = bare_deps(project=project)

    text = project_instructions(run_context(deps))

    assert f"This session works in {project.workdir}" in text
    assert "a checkout of http://repo" in text
    assert TREE.render("empty-directory") in text


def test_project_sentence_renders_no_checkout_without_a_workflow_url() -> None:
    project = ProjectDirInfo(project_id=PROJECT_ID, workdir="/nonexistent/x")
    deps = bare_deps(project=project)

    text = project_instructions(run_context(deps))

    assert "an empty project directory" in text


def test_exec_off_appends_the_exec_disabled_fragment(project: ProjectDirInfo) -> None:
    deps = bare_deps(project=project)
    assert deps.exec is None

    text = project_instructions(run_context(deps))

    assert TREE.render("exec-disabled") in text


def test_exec_disabled_chart_guide_join_has_one_blank_line(
    project: ProjectDirInfo,
) -> None:
    deps = bare_deps(project=project)

    text = project_instructions(run_context(deps))

    disabled_last_line = TREE.render("exec-disabled").splitlines()[-1]
    chart_guide_first_line = TREE.render("chart-guide").splitlines()[0]
    assert f"{disabled_last_line}\n\n{chart_guide_first_line}" in text
    assert f"{disabled_last_line}\n\n\n" not in text


def test_exec_on_appends_the_workflow_guidance_and_chart_guide(
    project: ProjectDirInfo,
) -> None:
    deps = bare_deps(
        project=project,
        exec=local_exec(),
    )

    text = project_instructions(run_context(deps))

    assert TREE.render("exec-workflow") in text
    assert TREE.render("chart-guide") in text
    assert TREE.render("exec-disabled") not in text
    assert "cancel_run" in text
    assert "blocking run_id" in text
    assert "a second read" in TREE.system


def test_exec_on_project_turn_teaches_exec_analysis(project: ProjectDirInfo) -> None:
    deps = bare_deps(
        project=project,
        exec=local_exec(),
    )

    text = " ".join(project_instructions(run_context(deps)).split())

    assert " ".join(TREE.render("analysis-exec").split()) in text
    assert 'pypsa.Network("' in text
    assert "clone_workflow" in text
    assert "n.statistics" in text


def test_exec_off_project_turn_carries_only_the_exec_disabled_guidance(
    project: ProjectDirInfo,
) -> None:
    deps = bare_deps(project=project)

    text = " ".join(project_instructions(run_context(deps)).split())

    assert " ".join(TREE.render("exec-disabled").split()) in text
    assert TREE.render("analysis-exec") not in text
    assert "analysis needs code execution" in text.lower()
    assert "charts still work" in text


def test_system_no_longer_steers_analysis_tools() -> None:
    assert "call `statistics`" not in TREE.system
    assert "network_metadata" not in TREE.system
    assert "run_python" not in TREE.system


def test_analysis_notice_joins_the_workflow_notice_with_one_blank_line(
    project: ProjectDirInfo,
) -> None:
    deps = bare_deps(
        project=project,
        exec=local_exec(),
    )

    text = project_instructions(run_context(deps))

    last_line = TREE.render("analysis-exec").splitlines()[-1]
    first_line = TREE.render("exec-workflow").splitlines()[0]
    assert f"{last_line}\n\n{first_line}" in text
    assert f"{last_line}\n\n\n" not in text


_LOCAL = BackendInfo(name="local", type="local", default=True)
_ZECM = BackendInfo(name="zecm", type="slurm-ssh", default=False)


def test_backends_fragment_lists_each_backend_and_marks_the_default(
    project: ProjectDirInfo,
) -> None:
    deps = bare_deps(
        project=project,
        exec=local_exec(),
        backends=[_LOCAL, _ZECM],
    )

    text = project_instructions(run_context(deps))

    assert "- local (local, default)\n- zecm (slurm-ssh)" in text
    assert TREE.render("backends-default", name="local") in text


def test_backends_fragment_without_a_default_says_to_always_pass_one(
    project: ProjectDirInfo,
) -> None:
    deps = bare_deps(
        project=project,
        backends=[
            BackendInfo(name="one", type="slurm-ssh", default=False),
            BackendInfo(name="two", type="slurm-ssh", default=False),
        ],
    )

    text = project_instructions(run_context(deps))

    assert TREE.render("backends-no-default") in text
    assert "- one (slurm-ssh)\n- two (slurm-ssh)" in text


def test_backends_fragment_renders_with_exec_off(project: ProjectDirInfo) -> None:
    deps = bare_deps(
        project=project,
        backends=[_LOCAL, _ZECM],
    )

    text = project_instructions(run_context(deps))

    assert "- zecm (slurm-ssh)" in text
    assert TREE.render("exec-disabled") in text


@pytest.mark.parametrize("backends", [[], [_LOCAL]])
def test_backends_fragment_absent_without_a_choice(
    backends: list[BackendInfo], project: ProjectDirInfo
) -> None:
    deps = bare_deps(
        project=project,
        backends=backends,
    )

    text = project_instructions(run_context(deps))

    assert "compute backends" not in text


async def test_halt_appends_the_halt_sentence_with_the_reason() -> None:
    deps = bare_deps()
    deps.halt = "monitor mon-1 armed on run a.yaml"

    text = monitor_notice(deps)

    assert text == TREE.render("halt", reason=deps.halt)
    assert "monitor mon-1 armed on run a.yaml" in text


# --- drift lints --------------------------------------------------------------


async def test_every_tool_mention_is_a_registered_tool_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A backticked tool name drifting from the family modules breaks this test."""
    mentioned = _backticked_tool_mentions(TREE.system)
    mentioned |= _backticked_tool_mentions(TREE.default.body)
    for skill in TREE.skills:
        mentioned |= _backticked_tool_mentions(skill.body)
    for fragment in TREE.fragments.values():
        mentioned |= _backticked_tool_mentions(fragment)

    assert mentioned, "expected at least one backticked tool mention"
    registered = await _registered_tool_names(monkeypatch, ["study"])
    skill_names = {skill.name for skill in TREE.skills}
    assert mentioned - skill_names <= registered, mentioned - skill_names - registered


async def test_every_subagent_tool_mention_is_in_its_own_toolset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A subagent body naming a primary tool it does not hold is a prompt bug."""
    primary = await _registered_tool_names(monkeypatch, ["study"])
    for config in TREE.subagents():
        toolsets = REGISTRY[config.name].agent.toolsets
        held = set().union(*(toolset_tool_names(t) for t in toolsets))
        named = _backticked_tool_mentions(config.body) & (primary | held)
        assert named & held, config.name
        assert named <= held, (config.name, named - held)


# --- stage-gated tools and the stage line ---------------------------------------

STAGES = ("scoping", "pre-bundle", "post-oracle")


def _stage_deps(
    project: ProjectDirInfo,
    exec_config: ExecConfig | None,
    *,
    stage: str | None,
    study: bool = True,
) -> TurnDeps:
    return bare_deps(
        project=project.model_copy(update={"stage": stage}),
        exec=local_exec(exec_config) if exec_config is not None else None,
        skills={"study"} if study else set(),
    )


@pytest.mark.parametrize("stage", STAGES)
async def test_submit_bundle_shows_from_pre_bundle_on(
    stage: str,
    project: ProjectDirInfo,
) -> None:
    names = await tool_names(_stage_deps(project, EXEC_CONFIG, stage=stage))

    assert ("submit_bundle" in names) is (stage != "scoping")


@pytest.mark.parametrize("stage", STAGES)
async def test_results_tools_wait_for_post_oracle_under_the_study(
    stage: str,
    project: ProjectDirInfo,
) -> None:
    names = await tool_names(_stage_deps(project, EXEC_CONFIG, stage=stage))

    shown = stage == "post-oracle"
    assert ("close_study" in names) is shown
    assert {"list_chart_sources", "create_chart"} <= names


@pytest.mark.parametrize("stage", STAGES)
async def test_results_tools_show_without_the_study_at_any_stage(
    stage: str,
    project: ProjectDirInfo,
) -> None:
    deps = _stage_deps(project, EXEC_CONFIG, stage=stage, study=False)

    names = await tool_names(deps)

    assert "close_study" not in names


async def test_close_study_shows_at_post_oracle_without_exec(
    project: ProjectDirInfo,
) -> None:
    deps = _stage_deps(project, None, stage="post-oracle")
    assert "close_study" in await tool_names(deps)
    pre = _stage_deps(project, None, stage="pre-bundle")
    assert "close_study" not in await tool_names(pre)


def test_stage_line_shows_with_study_and_stage(project: ProjectDirInfo) -> None:
    deps = _stage_deps(project, EXEC_CONFIG, stage="pre-bundle")

    text = project_instructions(run_context(deps))

    assert TREE.render("study-stage", stage="pre-bundle") in text


def test_stage_line_absent_without_study_or_stage(project: ProjectDirInfo) -> None:
    no_study = _stage_deps(project, EXEC_CONFIG, stage="scoping", study=False)
    no_stage = _stage_deps(project, EXEC_CONFIG, stage=None)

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
) -> None:
    """The callable set is whatever the gates show at that stage, never a list."""
    section = study_sections(TREE.skill("study").body)[heading]
    deps = _stage_deps(project, EXEC_CONFIG, stage=stage)
    deps.knowledge = KnowledgeConfig(
        root=str(FIXTURE_KNOWLEDGE_ROOT), model="pypsa-eur"
    )
    skill_names = {skill.name for skill in TREE.skills}

    mentioned = _backticked_tool_mentions(section) - skill_names

    assert mentioned
    assert mentioned <= await tool_names(deps), mentioned - await tool_names(deps)


# --- family gates --------------------------------------------------------------

EXEC_FREE_TOOLS = {
    "run_config",
    "get_run_status",
    "cancel_run",
    "monitor",
    "clone_workflow",
    "read_report",
    "save_report",
    "edit_report",
    "list_chart_sources",
    "create_chart",
    "list_networks",
    "get_policy_coverage",
    "query_policy",
    LOAD_TOOL_NAME,
}
KNOWLEDGE_TOOLS = {
    "get_carrier",
    "get_data_quality",
    "get_method",
    "get_topic_card",
    "list_carriers",
    "list_topics",
}


async def test_an_exec_off_turn_offers_the_exec_free_tools_only() -> None:
    names = await tool_names(bare_deps())

    assert names == EXEC_FREE_TOOLS


async def test_an_exec_on_turn_offers_delegate_naming_the_diagnostician() -> None:
    deps = bare_deps(exec=local_exec())

    names = await tool_names(deps)

    assert EXEC_TOOLS <= names
    assert "diagnostician" in await tool_description(deps, "delegate")
    assert "diagnostician" not in await tool_description(deps, "run_shell")


async def test_a_halted_turn_offers_no_tool() -> None:
    deps = bare_deps(
        exec=local_exec(),
        knowledge=KnowledgeConfig(root=str(FIXTURE_KNOWLEDGE_ROOT), model="pypsa-eur"),
        local_mode=True,
        skills={"study"},
    )
    assert await tool_names(deps)
    deps.halt = "x"

    assert await tool_names(deps) == set()


async def test_knowledge_tools_hide_without_a_knowledge_model_and_show_with_one() -> (
    None
):
    none = bare_deps()
    no_model = bare_deps(knowledge=KnowledgeConfig(root=str(FIXTURE_KNOWLEDGE_ROOT)))
    with_model = bare_deps(
        knowledge=KnowledgeConfig(root=str(FIXTURE_KNOWLEDGE_ROOT), model="pypsa-eur")
    )

    assert await tool_names(none) & KNOWLEDGE_TOOLS == set()
    assert await tool_names(no_model) & KNOWLEDGE_TOOLS == set()
    assert KNOWLEDGE_TOOLS <= await tool_names(with_model)


async def test_add_backend_shows_only_in_local_mode() -> None:
    assert "add_backend" in await tool_names(bare_deps(local_mode=True))
    assert "add_backend" not in await tool_names(bare_deps())


# --- the project block, over a project directory --------------------------------


def _project_deps(tmp_path: Path, **fields: object) -> TurnDeps:
    project = ProjectDirInfo(
        project_id=PROJECT_ID, workflow_url="http://repo", workdir=str(tmp_path)
    )
    return bare_deps(project=project, **fields)


def test_instructions_mention_the_project(tmp_path: Path) -> None:
    deps = _project_deps(tmp_path, exec=local_exec())

    text = project_instructions(run_context(deps))

    assert str(tmp_path) in text
    assert "git status" in text
    # create_workspace no longer exists
    assert "create_workspace" not in text


def test_project_instructions_without_exec_config(tmp_path: Path) -> None:
    """Without an exec config the clone guidance stays and workflow lines go."""
    text = project_instructions(run_context(_project_deps(tmp_path)))

    assert str(tmp_path) in text
    assert "clone_workflow" in text
    assert "git diff" not in text


def test_project_instructions_with_exec_config_keeps_exec_lines(tmp_path: Path) -> None:
    """With an exec config the exec-only workflow lines stay."""
    deps = _project_deps(tmp_path, exec=local_exec())

    text = project_instructions(run_context(deps))

    assert str(tmp_path) in text
    assert "git diff" in text
    assert "promote" not in text
