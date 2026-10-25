"""Tests for the context tree loader, over fixture trees and the packaged tree."""

import shutil
from pathlib import Path

import pytest

from pypsa_app.backend.agent.context import (
    CONTEXT_ROOT,
    DEFAULT_REQUEST_LIMIT,
    TREE,
    AgentSpec,
    ContextError,
    check_skill_names,
    load_tree,
)
from pypsa_app.backend.schemas.agent import LOAD_TOOL_NAME, SKILL_NAMES, STUDY_SKILL

FIXTURES = Path(__file__).parent / "fixtures" / "context"


def test_context_module_and_root_resolve() -> None:
    """A sanity check that the context.py module and context/ data dir coexist."""
    import pypsa_app.backend.agent.context as context_module

    assert context_module is not None
    assert CONTEXT_ROOT.is_dir()


# --- valid fixture tree ----------------------------------------------------


def test_valid_fixture_loads() -> None:
    tree = load_tree(FIXTURES / "valid")
    assert set(tree.agents) == {"main", "helper", "scout"}
    assert tree.default.name == "main"
    assert [spec.name for spec in tree.agents.values() if spec.mode == "primary"] == [
        "main"
    ]
    assert [spec.name for spec in tree.subagents()] == ["helper"]
    assert [spec.name for spec in tree.nested_agents()] == ["scout"]

    scout = tree.nested("scout")
    assert scout.request_limit == 6
    assert tree.prompt(scout) == "Scout nested-agent body.\n"
    with pytest.raises(ContextError):
        tree.nested("helper")

    helper = tree.agents["helper"]
    assert helper.mode == "subagent"
    assert helper.request_limit == 10

    assert len(tree.skills) == 1
    assert tree.skills[0].name == "demo"
    assert tree.skills[0].license == "MIT"
    assert tree.skills[0].metadata == {"owner": "test"}
    assert tree.skills[0].allowed_tools == ("toy",)
    assert tree.skill("demo") is tree.skills[0]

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
        "tools: [project]\ndefault: true\n---\n"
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
    ("broken-skill-missing-file", "SKILL.md"),
    ("broken-missing-fragment", "fragments"),
    ("broken-bad-fragment-placeholder", "no-checkout.md"),
    ("broken-unknown-fragment-file", "typo.md"),
    ("broken-invalid-template", "chat.md"),
    ("broken-skill-unknown-toolset", "SKILL.md"),
    ("broken-nested-with-tools", "scout.md"),
    ("broken-nested-with-grants", "scout.md"),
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


def test_packaged_tree_bob_is_the_one_primary() -> None:
    bob = TREE.agents["bob"]
    assert bob is TREE.default
    assert [s for s in TREE.agents.values() if s.mode == "primary"] == [bob]
    assert bob.tools == ("core", "scope", "analyse", "network", "project")


def test_packaged_tree_bob_teaches_the_report_write() -> None:
    """The report rule is Bob's body; the report's shape is `edit_report`'s
    own description, so the standing prompt carries no markdown contract."""
    from pypsa_app.backend.agent.tools import edit_report

    assert "edit_report" in TREE.default.body
    assert "`### <headline>`" not in TREE.system
    assert "`### <headline>`" in (edit_report.__doc__ or "")


def test_packaged_tree_ships_the_study_and_the_playground_skills() -> None:
    assert [skill.name for skill in TREE.skills] == ["playground", "study"]
    assert TREE.skill("playground").allowed_tools == ("toy",)
    assert {"artifact", "bundle", "runner", "check", "study"} <= set(
        TREE.skill("study").allowed_tools
    )
    with pytest.raises(ContextError):
        TREE.skill("nope")


def test_the_rename_convention_rides_on_the_network_tools() -> None:
    """The `-<Type>` rule is read where names are used (the network list and
    the SQL tool), not in the standing prompt."""
    from pypsa_app.backend.agent.project_tools import list_networks, query_network

    assert "`-<Type>` suffix" not in TREE.system
    assert "`-<Type>` suffix" in (list_networks.__doc__ or "")
    assert "names never change" in (list_networks.__doc__ or "")
    assert "`-<Type>` suffix" in (query_network.__doc__ or "")


def test_packaged_tree_has_only_the_diagnostician_subagent() -> None:
    assert [s.name for s in TREE.subagents()] == ["diagnostician"]


def test_packaged_tree_carries_the_five_nested_agents() -> None:
    assert [spec.name for spec in TREE.nested_agents()] == [
        "policy_researcher",
        "results_analyst",
        "runner",
        "scoper",
    ]


def test_packaged_tree_agents_are_all_specs() -> None:
    for spec in TREE.agents.values():
        assert isinstance(spec, AgentSpec)


def test_packaged_line_budget() -> None:
    """system plus every primary body stays under 250 lines (skills and
    fragments are measured with the turns that carry them).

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


def test_the_compaction_fragments_load_in_the_tree() -> None:
    from pypsa_app.backend.agent.context import TREE

    assert TREE.render("compaction")
    assert "$" not in TREE.render("compacted-history", summary="S")
    assert "S" in TREE.render("compacted-history", summary="S")
