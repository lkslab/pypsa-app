"""Instructions composed from the context tree, and the per-family gates."""

from pathlib import Path
from string import Template

import pytest
from pydantic_ai.models.function import AgentInfo, FunctionModel

from knowledge import KnowledgeError
from pypsa_app.backend.agent import (
    backends_tools,
    charts_tools,
    exec_tools,
    knowledge_tools,
    networks_tools,
    policy_tools,
    reports_tools,
    runs_tools,
    skills_tools,
    study_tools,
    subagents,
)
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.instructions import (
    backends_instructions,
    halt_instructions,
    monitor_instructions,
    primary_instructions,
    project_instructions,
    skill_instructions,
    study_instructions,
)
from pypsa_app.backend.agent.knowledge_tools import card_index
from pypsa_app.backend.agent.primary import FAMILIES
from pypsa_app.backend.agent.subagents import REGISTRY, toolset_tool_names
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.schemas.agent import LOAD_TOOL_NAME
from pypsa_app.backend.schemas.exec import ExecConfig
from pypsa_app.backend.schemas.turn import (
    ArmedMonitor,
    BackendInfo,
    ModelConfig,
    MonitorContext,
    ProjectDirInfo,
)
from pypsa_app.backend.services.agent.turn_input import TurnInput
from pypsa_app.backend.services.charts.presets import presets_prose
from tests.support.agent import (
    EXEC_CONFIG,
    EXEC_TOOLS,
    backticked_tool_mentions,
    bare_deps,
    collect_events,
    instructions_text,
    local_exec,
    make_turn,
    run_context,
    study_sections,
    tool_description,
    tool_names,
)
from tests.support.agent_llm import patch_build_model
from tests.support.knowledge import (
    FIXTURE_TREE,
    fixture_knowledge,
    fixture_policy,
    two_model_tree,
)
from tests.support.settings import settings_override

MODEL_CONTEXT = (
    "Alpha reads its cutouts from the shared archive.\n\n"
    "Alpha solves with highs unless told otherwise."
)
CHARTS_TEXT = Template(TREE.family("charts")).substitute(
    catalog=charts_tools.catalog(),
    presets=presets_prose(),
    figures=charts_tools.figures(),
)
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
    "describe_network",
    "list_topics",
    "get_policy_coverage",
    "create_chart",
    "place_charts",
}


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
        model=ModelConfig(
            model="claude-sonnet-4-5",
            api_key="k",
            base_url="https://api.anthropic.com/v1/",
        ),
        exec=EXEC_CONFIG,
        project=ProjectDirInfo(
            project_id=PROJECT_ID,
            workflow_url="http://repo",
            workdir=f"/nonexistent/projects/{PROJECT_ID}",
            stage="post-oracle",
        ),
        knowledge=fixture_knowledge(),
        policy=fixture_policy(),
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
    return {
        tool.name for tool in (*captured[0].function_tools, *captured[0].output_tools)
    }


# --- instructions composition ------------------------------------------------


def test_primary_instructions_are_the_primary_text() -> None:
    assert primary_instructions(run_context(bare_deps())) == TREE.primary


def test_skills_instructions_carry_the_text_and_the_catalog() -> None:
    text = skills_tools.instructions(run_context(bare_deps()))

    assert text.startswith(f"{TREE.family('skills')}\n\n{TREE.render('skill-catalog')}")
    assert f"- study: {TREE.skill('study').description}" in text


def test_skill_instructions_carry_only_loaded_bodies() -> None:
    deps = bare_deps()
    assert skill_instructions(run_context(deps)) == ""
    deps.skills.add("study")
    assert skill_instructions(run_context(deps)) == TREE.skill("study").body.rstrip(
        "\n"
    )


_FAMILY_FILES = {
    "exec": exec_tools,
    "runs": runs_tools,
    "reports": reports_tools,
    "charts": charts_tools,
    "networks": networks_tools,
    "knowledge": knowledge_tools,
    "policy": policy_tools,
    "backends": backends_tools,
    "study": study_tools,
    "subagents": subagents,
}


def _on_deps(family: str, project: ProjectDirInfo) -> TurnDeps:
    """Deps whose turn holds the family's gate open."""
    return bare_deps(
        project=project,
        exec=local_exec() if family in {"exec", "subagents"} else None,
        knowledge=fixture_knowledge() if family == "knowledge" else None,
        policy=fixture_policy() if family == "policy" else None,
        skills={"study"} if family == "study" else set(),
        local_mode=family == "backends",
    )


# The charts family renders its catalog into its text; its own tests hold it.
@pytest.mark.parametrize("family", sorted(set(_FAMILY_FILES) - {"charts"}))
def test_family_instructions_return_the_file_text_while_the_gate_holds(
    family: str, project: ProjectDirInfo
) -> None:
    module = _FAMILY_FILES[family]
    deps = _on_deps(family, project)
    assert module.available(deps)

    expected = CHARTS_TEXT if family == "charts" else TREE.family(family)
    assert module.instructions(run_context(deps)) == expected


@pytest.mark.parametrize(
    "family", ["knowledge", "policy", "study", "backends", "subagents"]
)
def test_family_instructions_are_none_while_the_gate_is_shut(
    family: str, project: ProjectDirInfo
) -> None:
    deps = bare_deps(project=project)
    assert not _FAMILY_FILES[family].available(deps)

    assert _FAMILY_FILES[family].instructions(run_context(deps)) is None


def test_exec_instructions_return_the_off_text_on_an_exec_off_turn(
    project: ProjectDirInfo,
) -> None:
    deps = bare_deps(project=project)

    text = exec_tools.instructions(run_context(deps))

    assert text == TREE.family_off("exec")
    assert text is not None
    assert "analysis needs code execution" in text.lower()
    assert "charts still work" in text
    assert not backticked_tool_mentions(text)


def test_only_the_exec_family_has_an_off_text() -> None:
    assert [f for f in TREE.family_ids if TREE.family_off(f) is not None] == ["exec"]


async def test_a_real_turn_orders_the_parts_stable_first(
    project: ProjectDirInfo,
) -> None:
    project = project.model_copy(update={"specs_block": "SPECS-BLOCK"})
    deps = bare_deps(
        project=project,
        exec=local_exec(),
        knowledge=fixture_knowledge(),
        policy=fixture_policy(),
        skills={"study"},
        local_mode=True,
        backends=[_LOCAL, _ZECM],
        monitors=MonitorContext(
            armed=[
                ArmedMonitor(
                    id="mon-1",
                    kind="run",
                    subject_id="r1",
                    name="a.yaml",
                    started_at="2026-01-01",
                )
            ],
            notes=["note-1"],
        ),
    )
    deps.halt = "HALT-REASON"

    text = await instructions_text(deps)

    parts = [
        TREE.primary,
        TREE.family("exec"),
        TREE.family("runs"),
        TREE.family("reports"),
        CHARTS_TEXT,
        TREE.family("networks"),
        TREE.family("knowledge"),
        TREE.family("policy"),
        TREE.family("backends"),
        TREE.family("study"),
        TREE.family("skills"),
        TREE.family("subagents"),
        card_index(fixture_knowledge()),
        TREE.skill("study").body.strip(),
        "This session works in",
        TREE.render("study-stage", stage="post-oracle"),
        "SPECS-BLOCK",
        "- local (local, default)",
        TREE.render("armed-monitors"),
        TREE.render("since-last-turn"),
        TREE.render("halt", reason="HALT-REASON"),
    ]
    positions = [text.index(part) for part in parts]
    assert positions == sorted(positions)
    assert text.endswith(TREE.render("halt", reason="HALT-REASON"))
    # one blank line between consecutive parts
    for earlier, later in [
        (TREE.primary, TREE.family("exec")),
        (TREE.family("exec"), TREE.family("runs")),
        (CHARTS_TEXT, TREE.family("networks")),
        (TREE.family("subagents"), card_index(fixture_knowledge())),
        (card_index(fixture_knowledge()), MODEL_CONTEXT),
        (MODEL_CONTEXT, TREE.skill("study").body.strip()),
    ]:
        assert f"{earlier}\n\n{later}" in text


async def test_the_rendered_text_has_no_double_blank_line(
    project: ProjectDirInfo,
) -> None:
    on = bare_deps(
        project=project,
        exec=local_exec(),
        skills={"study"},
        backends=[_LOCAL, _ZECM],
    )
    off = bare_deps(project=project)

    for deps in (on, off):
        assert "\n\n\n" not in await instructions_text(deps)


async def test_an_exec_off_turn_carries_the_off_text_and_no_exec_text(
    project: ProjectDirInfo,
) -> None:
    text = await instructions_text(bare_deps(project=project))

    assert TREE.family("exec") not in text
    assert TREE.family_off("exec") in text
    assert CHARTS_TEXT in text
    assert TREE.family("knowledge") not in text


async def test_an_exec_on_turn_carries_exec_and_the_content_pins(
    project: ProjectDirInfo,
) -> None:
    text = " ".join(
        (await instructions_text(bare_deps(project=project, exec=local_exec()))).split()
    )

    assert " ".join(TREE.family("exec").split()) in text
    assert TREE.family_off("exec") not in text
    assert 'pypsa.Network("' in text
    assert "clone_workflow" in text
    assert "n.statistics" in text
    assert "cancel_run" in text
    assert "blocking run_id" in text
    assert "a second read" in text


def test_system_no_longer_steers_analysis_tools() -> None:
    assert "call `statistics`" not in TREE.primary
    assert "network_metadata" not in TREE.primary
    assert "run_python" not in TREE.primary
    assert not backticked_tool_mentions(TREE.primary) - {"ask", "load_skill", "study"}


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
        "dry_run",
        "edit_file",
        "fetch_files",
        "read_file",
        "run_python",
        "run_shell",
        "write_file",
        # runs
        "cancel_run",
        "clone_workflow",
        "get_run_status",
        "monitor",
        "run_config",
        # reports
        "create_report",
        "edit_report",
        "list_reports",
        "read_report",
        "save_report",
        # charts
        "create_chart",
        "describe_file",
        "place_charts",
        "read_chart",
        # networks
        "list_networks",
        "describe_network",
        # knowledge
        "get_carrier",
        "get_data_quality",
        "get_quantity",
        "get_input_figures",
        "list_models",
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
        "ask",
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
    assert "clone_workflow" not in text


def test_project_sentence_renders_no_checkout_without_a_workflow_url() -> None:
    project = ProjectDirInfo(project_id=PROJECT_ID, workdir="/nonexistent/x")
    deps = bare_deps(project=project)

    text = project_instructions(run_context(deps))

    assert "an empty project directory" in text


def test_an_uncloned_project_on_one_model_gets_the_clone_now_rule(
    tmp_path: Path,
) -> None:
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_model="alpha")
    project = ProjectDirInfo(project_id=PROJECT_ID, workdir=str(tmp_path))

    text = project_instructions(run_context(bare_deps(project=project)))

    assert "call `clone_workflow` now" in text
    assert "- alpha (Alpha" not in text


def test_an_uncloned_project_on_several_models_lists_them_and_the_rebind_window(
    tmp_path: Path,
) -> None:
    settings_override(
        knowledge_dir=str(two_model_tree(tmp_path)), default_model="alpha"
    )
    project = ProjectDirInfo(
        project_id=PROJECT_ID, workdir=str(tmp_path), model_id="alpha"
    )

    text = project_instructions(run_context(bare_deps(project=project)))

    assert "- alpha (Alpha, default)\n- beta (Beta)" in text
    assert "bound to alpha" in text
    assert '"ref"' in text
    assert '"url"' in text
    assert "after that the model is fixed" in text
    assert "call `clone_workflow` now" not in text


def test_an_unbound_uncloned_project_names_the_default_a_bare_clone_takes(
    tmp_path: Path,
) -> None:
    settings_override(knowledge_dir=str(two_model_tree(tmp_path)), default_model="beta")
    project = ProjectDirInfo(project_id=PROJECT_ID, workdir=str(tmp_path))

    text = project_instructions(run_context(bare_deps(project=project)))

    assert "- alpha (Alpha)\n- beta (Beta, default)" in text
    assert "takes the default `beta`" in text


def test_an_uncloned_project_on_a_broken_registry_raises(tmp_path: Path) -> None:
    root = two_model_tree(tmp_path)
    settings_override(knowledge_dir=str(root), default_model="alpha")
    manifest = root / "models" / "beta" / "model.yaml"
    manifest.write_text(manifest.read_text().replace("id: beta", "id: gamma"))
    project = ProjectDirInfo(project_id=PROJECT_ID, workdir=str(tmp_path))

    with pytest.raises(KnowledgeError):
        project_instructions(run_context(bare_deps(project=project)))


def test_a_cloned_project_gets_no_choosing_rule(tmp_path: Path) -> None:
    settings_override(
        knowledge_dir=str(two_model_tree(tmp_path)), default_model="alpha"
    )
    project = ProjectDirInfo(
        project_id=PROJECT_ID,
        workdir=str(tmp_path),
        workflow_url="https://example.org/org/alpha.git",
        model_id="alpha",
    )

    text = project_instructions(run_context(bare_deps(project=project)))

    assert TREE.render("choose-model-shared") not in text
    assert "- beta (Beta)" not in text
    assert "clone_workflow" not in text


def test_project_sentence_renders_the_unprofiled_paragraph(
    project: ProjectDirInfo,
) -> None:
    deps = bare_deps(project=project)

    text = project_instructions(run_context(deps))

    assert TREE.render("unprofiled") in text
    assert "bound to no registry model" in text
    assert "do not apply" not in text
    assert "stage" not in text


def test_project_sentence_omits_the_unprofiled_paragraph_when_profiled(
    project: ProjectDirInfo,
) -> None:
    project = project.model_copy(update={"model_id": "pypsa-eur"})

    text = project_instructions(run_context(bare_deps(project=project)))

    assert "no profile" not in text
    assert "a checkout of http://repo (pypsa-eur)" in text


_LOCAL = BackendInfo(name="local", type="local", default=True)
_ZECM = BackendInfo(name="zecm", type="slurm-ssh", default=False)


def test_backends_instructions_list_each_backend_and_mark_the_default() -> None:
    deps = bare_deps(backends=[_LOCAL, _ZECM])

    text = backends_instructions(run_context(deps))

    assert text is not None
    assert "- local (local, default)\n- zecm (slurm-ssh)" in text
    assert TREE.render("backends-default", name="local") in text
    assert text.startswith("These are the compute backends the user can run on.")


def test_backends_instructions_without_a_default_say_to_always_pass_one() -> None:
    deps = bare_deps(
        backends=[
            BackendInfo(name="one", type="slurm-ssh", default=False),
            BackendInfo(name="two", type="slurm-ssh", default=False),
        ],
    )

    text = backends_instructions(run_context(deps))

    assert text is not None
    assert TREE.render("backends-no-default") in text
    assert "- one (slurm-ssh)\n- two (slurm-ssh)" in text
    assert "always pass one" in text


@pytest.mark.parametrize("backends", [[], [_LOCAL]])
def test_backends_instructions_are_none_without_a_choice(
    backends: list[BackendInfo],
) -> None:
    assert backends_instructions(run_context(bare_deps(backends=backends))) is None


def test_monitor_instructions_are_none_when_nothing_is_armed_or_noted() -> None:
    assert monitor_instructions(run_context(bare_deps())) is None
    empty = bare_deps(monitors=MonitorContext())
    assert monitor_instructions(run_context(empty)) is None


def test_monitor_instructions_list_the_armed_monitors_and_the_notes() -> None:
    deps = bare_deps(
        monitors=MonitorContext(
            armed=[
                ArmedMonitor(
                    id="mon-1",
                    kind="run",
                    subject_id="r1",
                    name="a.yaml",
                    started_at="t0",
                )
            ],
            notes=["n1"],
        )
    )

    text = monitor_instructions(run_context(deps))

    assert text == (
        f"{TREE.render('armed-monitors')}\n"
        "- run a.yaml, id r1, monitor mon-1, armed t0, deadline none\n"
        f"{TREE.render('since-last-turn')}\n- n1"
    )


def test_halt_instructions_render_the_halt_line_with_the_reason() -> None:
    deps = bare_deps()
    assert halt_instructions(run_context(deps)) is None
    deps.halt = "monitor mon-1 armed on run a.yaml"

    text = halt_instructions(run_context(deps))

    assert text == TREE.render("halt", reason=deps.halt)
    assert "monitor mon-1 armed on run a.yaml" in text


# --- drift lints --------------------------------------------------------------


async def test_every_tool_mention_is_a_registered_tool_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A backticked tool name drifting from the family modules breaks this test."""
    mentioned = backticked_tool_mentions(TREE.primary)
    for text in (*TREE.families.values(), *TREE.family_offs.values()):
        mentioned |= backticked_tool_mentions(text)
    for skill in TREE.skills:
        mentioned |= backticked_tool_mentions(skill.body)
    for fragment in TREE.fragments.values():
        mentioned |= backticked_tool_mentions(fragment)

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
        named = backticked_tool_mentions(config.body) & (primary | held)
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
    assert "create_chart" in names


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


def test_study_instructions_render_the_stage_and_the_specs(
    project: ProjectDirInfo,
) -> None:
    deps = _stage_deps(project, EXEC_CONFIG, stage="pre-bundle")
    deps.project.specs_block = "SPECS-BLOCK"

    text = study_instructions(run_context(deps))

    assert text == (
        f"{TREE.render('study-stage', stage='pre-bundle')}\n\n"
        f"{TREE.render('study-specs', specs='SPECS-BLOCK')}"
    )


def test_study_instructions_without_specs_are_the_stage_line(
    project: ProjectDirInfo,
) -> None:
    deps = _stage_deps(project, EXEC_CONFIG, stage="pre-bundle")

    text = study_instructions(run_context(deps))

    assert text == TREE.render("study-stage", stage="pre-bundle")


def test_study_instructions_are_none_without_study_or_stage(
    project: ProjectDirInfo,
) -> None:
    no_study = _stage_deps(project, EXEC_CONFIG, stage="scoping", study=False)
    no_stage = _stage_deps(project, EXEC_CONFIG, stage=None)

    for deps in (no_study, no_stage):
        assert study_instructions(run_context(deps)) is None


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
    deps.knowledge = fixture_knowledge()
    deps.policy = fixture_policy()
    skill_names = {skill.name for skill in TREE.skills}

    mentioned = backticked_tool_mentions(section) - skill_names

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
    "list_reports",
    "create_report",
    "save_report",
    "edit_report",
    "create_chart",
    "describe_file",
    "place_charts",
    "read_chart",
    "list_networks",
    "describe_network",
    LOAD_TOOL_NAME,
    "ask",
}
KNOWLEDGE_TOOLS = {
    "get_carrier",
    "get_data_quality",
    "get_method",
    "get_quantity",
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


async def test_delegate_names_the_reviewer_only_with_exec_and_the_study_skill() -> None:
    both = bare_deps(exec=local_exec(), skills={"study"})
    no_skill = bare_deps(exec=local_exec())
    no_exec = bare_deps(skills={"study"})

    assert "bundle_reviewer" in await tool_description(both, "delegate")
    assert "bundle_reviewer" not in await tool_description(no_skill, "delegate")
    assert "bundle_reviewer" not in await tool_names(no_exec)


async def test_a_halted_turn_offers_no_tool() -> None:
    deps = bare_deps(
        exec=local_exec(),
        knowledge=fixture_knowledge(),
        policy=fixture_policy(),
        local_mode=True,
        skills={"study"},
    )
    assert await tool_names(deps)
    deps.halt = "x"

    assert await tool_names(deps) == set()


async def test_knowledge_tools_hide_without_a_handle_and_show_with_one() -> None:
    assert await tool_names(bare_deps()) & KNOWLEDGE_TOOLS == set()
    assert KNOWLEDGE_TOOLS <= await tool_names(bare_deps(knowledge=fixture_knowledge()))


async def test_add_backend_shows_only_in_local_mode() -> None:
    assert "add_backend" in await tool_names(bare_deps(local_mode=True))
    assert "add_backend" not in await tool_names(bare_deps())


# --- the project block, over a project directory --------------------------------


def _project_deps(tmp_path: Path, **fields: object) -> TurnDeps:
    project = ProjectDirInfo(
        project_id=PROJECT_ID, workflow_url="http://repo", workdir=str(tmp_path)
    )
    return bare_deps(project=project, **fields)


async def test_instructions_mention_the_project(tmp_path: Path) -> None:
    deps = _project_deps(tmp_path, exec=local_exec())

    text = await instructions_text(deps)

    assert str(tmp_path) in text
    assert "git status" in text
    # create_workspace no longer exists
    assert "create_workspace" not in text


async def test_instructions_without_exec_config(tmp_path: Path) -> None:
    """Without an exec config the clone guidance stays and workflow lines go."""
    project = ProjectDirInfo(project_id=PROJECT_ID, workdir=str(tmp_path))
    text = await instructions_text(bare_deps(project=project))

    assert str(tmp_path) in text
    assert "clone_workflow" in text
    assert "git diff" not in text


async def test_instructions_with_exec_config_keep_exec_lines(tmp_path: Path) -> None:
    """With an exec config the exec-only workflow lines stay."""
    deps = _project_deps(tmp_path, exec=local_exec())

    text = await instructions_text(deps)

    assert str(tmp_path) in text
    assert "git diff" in text
    assert "promote" not in text
