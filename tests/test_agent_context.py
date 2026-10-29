"""Tests for the context tree loader, over fixture trees and the packaged tree."""

import shutil
from pathlib import Path

import pytest

from pypsa_app.backend.agent.context import (
    CONTEXT_ROOT,
    DEFAULT_REQUEST_LIMIT,
    FRAGMENTS,
    TREE,
    AgentSpec,
    ContextError,
    check_skill_names,
    load_tree,
)
from pypsa_app.backend.schemas.agent import LOAD_TOOL_NAME, SKILL_NAMES, STUDY_SKILL
from tests.helpers.agent import STUDY_HEADINGS, study_sections

FIXTURES = Path(__file__).parent / "fixtures" / "context"


def test_context_module_and_root_resolve() -> None:
    """A sanity check that the context.py module and context/ data dir coexist."""
    import pypsa_app.backend.agent.context as context_module

    assert context_module is not None
    assert CONTEXT_ROOT.is_dir()


# --- valid fixture tree ----------------------------------------------------


def test_valid_fixture_loads() -> None:
    tree = load_tree(FIXTURES / "valid")
    assert set(tree.agents) == {"main", "helper"}
    assert tree.default.name == "main"
    assert [spec.name for spec in tree.agents.values() if spec.mode == "primary"] == [
        "main"
    ]
    assert [spec.name for spec in tree.subagents()] == ["helper"]

    helper = tree.agents["helper"]
    assert helper.mode == "subagent"
    assert helper.request_limit == 10

    assert len(tree.skills) == 1
    assert tree.skills[0].name == "demo"
    assert tree.skills[0].license == "MIT"
    assert tree.skills[0].metadata == {"owner": "test"}
    assert tree.skills[0].allowed_tools == ("knowledge",)

    from pypsa_app.backend.agent.context import FRAGMENTS

    assert set(tree.fragments) == set(FRAGMENTS)


def test_tree_agents_and_fragments_are_read_only() -> None:
    """`ContextTree.agents`/`fragments` are `MappingProxyType`, not a plain
    dict, so a caller cannot mutate the shared tree through them."""
    tree = load_tree(FIXTURES / "valid")
    with pytest.raises(TypeError):
        tree.agents["main"] = tree.agents["main"]  # type: ignore[index]
    with pytest.raises(TypeError):
        tree.fragments["halt"] = "x"  # type: ignore[index]


def test_skill_lookup() -> None:
    tree = load_tree(FIXTURES / "valid")
    assert tree.skill_names == {"demo"}
    assert tree.skill("demo") is tree.skills[0]
    with pytest.raises(ContextError):
        tree.skill("nope")


def test_prompt_primary_is_system_then_body() -> None:
    tree = load_tree(FIXTURES / "valid")
    primary = tree.agents["main"]
    assert tree.prompt(primary) == f"{tree.system}\n{primary.body}"


def test_prompt_primary_with_empty_body_is_system_alone(tmp_path: Path) -> None:
    """An empty body is a legitimate primary shape: `prompt` collapses to the
    system prose alone instead of leaving a dangling join."""
    root = tmp_path / "tree"
    shutil.copytree(FIXTURES / "valid", root)
    (root / "agents" / "main.md").write_text(
        '---\nname: main\ndescription: "Quiet."\nmode: primary\n'
        "tools: [core]\ndefault: true\n---\n"
    )
    tree = load_tree(root)
    assert tree.default.body == ""
    assert tree.prompt(tree.default) == tree.system


def test_render_substitutes_and_raises_on_missing_value() -> None:
    tree = load_tree(FIXTURES / "valid")
    assert "x" in tree.render("halt", reason="x")
    with pytest.raises(ContextError):
        tree.render("halt")


def test_render_unknown_fragment_raises() -> None:
    tree = load_tree(FIXTURES / "valid")
    with pytest.raises(ContextError):
        tree.render("nope")


def test_render_chart_guide_braces_survive() -> None:
    """A fragment with no placeholders passes through unchanged, JSON braces
    included: string.Template only touches $identifiers."""
    tree = load_tree(FIXTURES / "valid")
    rendered = tree.render("chart-guide")
    assert '{"version": 1, "option": {}}' in rendered


def test_subagent_lookup_and_default_request_limit(tmp_path: Path) -> None:
    tree = load_tree(FIXTURES / "valid")
    assert tree.subagent("helper").request_limit == 10
    with pytest.raises(ContextError):
        tree.subagent("main")
    with pytest.raises(ContextError):
        tree.subagent("nope")
    root = tmp_path / "tree"
    shutil.copytree(FIXTURES / "valid", root)
    (root / "agents" / "plain.md").write_text(
        '---\nname: plain\ndescription: "No limit."\nmode: subagent\n---\nBody.\n'
    )
    assert load_tree(root).subagent("plain").request_limit == DEFAULT_REQUEST_LIMIT


# --- broken fixtures ---------------------------------------------------------

_BROKEN: list[tuple[str, str]] = [
    ("broken-missing-system", "SYSTEM.md"),
    ("broken-no-frontmatter", "main.md"),
    ("broken-bad-yaml", "main.md"),
    ("broken-unknown-key", "main.md"),
    ("broken-missing-key", "main.md"),
    ("broken-subagent-with-tools", "helper.md"),
    ("broken-subagent-with-grants", "helper.md"),
    ("broken-subagent-with-default", "helper.md"),
    ("broken-agent-name-mismatch", "wrong.md"),
    ("broken-unknown-toolset", "main.md"),
    ("broken-no-default", "agents"),
    ("broken-multiple-default", "agents"),
    ("broken-skill-name-mismatch", "SKILL.md"),
    ("broken-reserved-skill-name", "SKILL.md"),
    ("broken-second-primary", "exactly one primary"),
    ("broken-skill-unknown-toolset", "nope"),
    ("broken-skill-missing-file", "SKILL.md"),
    ("broken-missing-fragment", "fragments"),
    ("broken-bad-fragment-placeholder", "no-checkout.md"),
    ("broken-unknown-fragment-file", "typo.md"),
    ("broken-invalid-template", "exec-disabled.md"),
]


@pytest.mark.parametrize(("fixture_name", "mentions"), _BROKEN)
def test_broken_fixture_raises_context_error(fixture_name: str, mentions: str) -> None:
    with pytest.raises(ContextError) as exc_info:
        load_tree(FIXTURES / fixture_name)
    assert mentions in str(exc_info.value)


def test_broken_fixture_directories_are_all_exercised() -> None:
    """Every tests/fixtures/context/broken-* directory has a matching test above."""
    on_disk = {p.name for p in FIXTURES.iterdir() if p.name.startswith("broken-")}
    covered = {name for name, _ in _BROKEN}
    assert on_disk == covered


# --- packaged tree -----------------------------------------------------------


def test_packaged_tree_has_one_primary_assistant() -> None:
    assert TREE.default.name == "assistant"
    assert [s for s in TREE.agents.values() if s.mode == "primary"] == [TREE.default]
    assert TREE.default.tools == (
        "core",
        "knowledge",
        "policy",
        "chart",
        "runs",
    )


def test_packaged_tree_study_is_a_skill_with_its_own_toolsets() -> None:
    assert TREE.skill_names == {"study"}
    study = TREE.skill("study")
    assert study.allowed_tools == ("study",)
    assert ".pypsa-app/ inside the project directory is app state" in study.body
    assert "report.md" not in study.body
    assert "Findings" in study.body
    assert "due figure" not in study.body
    assert "edit_report" in TREE.system
    assert "### <headline>" in TREE.system
    assert "::chart{...}" in TREE.system
    assert "::chart" in study.body


def test_packaged_tree_system_teaches_the_rename_convention() -> None:
    assert "`-<Type>` suffix" in TREE.system
    assert "names never change" in TREE.system


def test_packaged_tree_has_only_the_diagnostician_subagent() -> None:
    assert [s.name for s in TREE.subagents()] == ["diagnostician"]


def test_packaged_tree_agents_are_all_primary_specs() -> None:
    for spec in TREE.agents.values():
        assert isinstance(spec, AgentSpec)


def test_packaged_line_budget() -> None:
    """system plus every primary and skill body stays under 250 lines.

    Moved from test_agent_interview.py's CONSULTANT/STUDY line-count check,
    now measured against the tree instead of the retired string constants.
    """
    total_lines = TREE.system.count("\n") + sum(
        spec.body.count("\n") for spec in [TREE.default, *TREE.skills]
    )
    assert total_lines < 250


def test_packaged_tree_matches_the_contract_skill_names() -> None:
    assert TREE.skill_names == SKILL_NAMES
    assert STUDY_SKILL in SKILL_NAMES
    assert LOAD_TOOL_NAME == "load_skill"
    check_skill_names(TREE)


def test_mismatched_tree_raises_naming_the_difference() -> None:
    tree = load_tree(FIXTURES / "valid")
    with pytest.raises(RuntimeError, match="study"):
        check_skill_names(tree)


def test_tree_has_no_dead_surface() -> None:
    assert not hasattr(TREE, "primaries")


@pytest.mark.parametrize(
    "dead",
    [
        "gap_assessment",
        "schema_version",
        "usable",
        "ensure_baseline",
        "resolution_variant",
        "energy_brockhaus",
        "draft",
    ],
)
def test_packaged_prompt_text_names_no_dead_knowledge_terms(dead: str) -> None:
    text = f"{TREE.system}\n{TREE.skill('study').body}"
    assert dead not in text


def test_study_skill_has_the_three_stage_headings_in_order() -> None:
    sections = study_sections(TREE.skill("study").body)

    assert tuple(k for k in sections if k) == STUDY_HEADINGS


def test_study_skill_sections_stay_within_their_budgets() -> None:
    sections = study_sections(TREE.skill("study").body)
    budgets = {
        "": 25,
        "## Scoping": 50,
        "## Pre-bundle": 15,
        "## Post-oracle": 40 + 3,  # the trailing .pypsa-app/ clause rides here
    }

    for heading, budget in budgets.items():
        assert sections[heading].count("\n") <= budget, heading


def test_study_skill_never_passes_a_stage_to_check_study() -> None:
    assert 'check_study("' not in TREE.skill("study").body


def test_study_skill_names_the_six_study_tools() -> None:
    body = TREE.skill("study").body

    for name in (
        "settle_spec",
        "drop_spec",
        "write_bundle",
        "check_study",
        "submit_bundle",
        "close_study",
    ):
        assert f"`{name}`" in body, name


def test_the_study_specs_fragment_takes_the_specs_block() -> None:
    assert "study-specs" in FRAGMENTS
    assert FRAGMENTS["study-specs"] == frozenset({"specs"})
    assert "SPECS-BLOCK" in TREE.render("study-specs", specs="SPECS-BLOCK")


def test_the_compaction_fragments_load_in_the_tree() -> None:
    from pypsa_app.backend.agent.context import TREE

    assert TREE.render("compaction")
    assert "$" not in TREE.render("compacted-history", summary="S")
    assert "S" in TREE.render("compacted-history", summary="S")


def test_the_analysis_fragments_load_in_the_tree() -> None:
    from pypsa_app.backend.agent.context import TREE

    assert "run_python" in TREE.render("analysis-exec")
    assert "clone_workflow" in TREE.render("analysis-exec")
    with pytest.raises(ContextError):
        TREE.render("analysis-typed")
