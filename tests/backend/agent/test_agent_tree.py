"""Tests for the context tree loader, over fixture trees and the packaged tree."""

import shutil
from pathlib import Path

import pytest

from pypsa_app.backend.agent.tree import (
    CONTEXT_ROOT,
    DEFAULT_REQUEST_LIMIT,
    TREE,
    SubagentSpec,
    Tree,
    TreeError,
    check_skill_names,
    load_tree,
)
from pypsa_app.backend.schemas.agent import LOAD_TOOL_NAME, SKILL_NAMES, STUDY_SKILL
from tests.support.agent import STUDY_HEADINGS, study_sections

FIXTURES = Path(__file__).parents[2] / "fixtures" / "context"


def test_tree_module_and_root_resolve() -> None:
    """A sanity check that the tree.py module and context/ data dir coexist."""
    assert isinstance(TREE, Tree)
    assert CONTEXT_ROOT.is_dir()
    assert not (CONTEXT_ROOT.parent / "context.py").exists()


# --- valid fixture tree ----------------------------------------------------


def test_valid_fixture_loads() -> None:
    tree = load_tree(FIXTURES / "valid")
    assert tree.primary == (
        "You are a test assistant. This is the primary text for the valid\n"
        "fixture tree."
    )
    assert tree.family_ids == {"demo"}
    assert tree.family("demo") == "Demo family text."
    assert tree.family_off("demo") == "Demo family is off."
    assert [spec.name for spec in tree.subagents()] == ["helper"]
    assert tree.subagent("helper").request_limit == 10

    assert len(tree.skills) == 1
    assert tree.skills[0].name == "demo"
    assert tree.skills[0].license == "MIT"
    assert tree.skills[0].metadata == {"owner": "test"}

    assert tree.fragment_names == {"halt", "braces"}


def test_family_lookups() -> None:
    tree = load_tree(FIXTURES / "valid")
    with pytest.raises(TreeError):
        tree.family("nope")
    assert tree.family_off("nope") is None


def test_family_without_off_text_has_none(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    shutil.copytree(FIXTURES / "valid", root)
    (root / "families" / "demo.off.md").unlink()
    tree = load_tree(root)
    assert tree.family_off("demo") is None
    assert tree.family("demo")


def test_tree_mappings_are_read_only() -> None:
    """The mappings are `MappingProxyType`, not plain dicts, so a caller
    cannot mutate the shared tree through them."""
    tree = load_tree(FIXTURES / "valid")
    with pytest.raises(TypeError):
        tree.fragments["halt"] = "x"  # type: ignore[index]
    with pytest.raises(TypeError):
        tree.families["demo"] = "x"  # type: ignore[index]
    with pytest.raises(TypeError):
        tree.subagent_specs["helper"] = tree.subagent("helper")  # type: ignore[index]


def test_skill_lookup() -> None:
    tree = load_tree(FIXTURES / "valid")
    assert tree.skill_names == {"demo"}
    assert tree.skill("demo") is tree.skills[0]
    with pytest.raises(TreeError):
        tree.skill("nope")


def test_render_substitutes_and_raises_on_missing_value() -> None:
    tree = load_tree(FIXTURES / "valid")
    assert "x" in tree.render("halt", reason="x")
    with pytest.raises(TreeError):
        tree.render("halt")


def test_render_unknown_fragment_raises() -> None:
    tree = load_tree(FIXTURES / "valid")
    with pytest.raises(TreeError):
        tree.render("nope")


def test_render_braces_survive() -> None:
    """A fragment with no placeholders passes through unchanged, JSON braces
    included: string.Template only touches $identifiers."""
    tree = load_tree(FIXTURES / "valid")
    assert '{"version": 1, "option": {}}' in tree.render("braces")


def test_subagent_lookup_and_default_request_limit(tmp_path: Path) -> None:
    tree = load_tree(FIXTURES / "valid")
    assert tree.subagent("helper").request_limit == 10
    with pytest.raises(TreeError):
        tree.subagent("nope")
    root = tmp_path / "tree"
    shutil.copytree(FIXTURES / "valid", root)
    (root / "subagents" / "plain.md").write_text(
        '---\nname: plain\ndescription: "No limit."\n---\nBody.\n'
    )
    plain = load_tree(root).subagent("plain")
    assert isinstance(plain, SubagentSpec)
    assert plain.request_limit == DEFAULT_REQUEST_LIMIT == 12


def test_tree_without_families_dir_has_empty_family_mappings(tmp_path: Path) -> None:
    root = tmp_path / "tree"
    root.mkdir()
    (root / "primary.md").write_text("Primary.\n")
    tree = load_tree(root)
    assert tree.primary == "Primary."
    assert tree.family_ids == frozenset()
    assert tree.subagents() == []
    assert tree.fragment_names == frozenset()


# --- broken fixtures ---------------------------------------------------------

_BROKEN: list[tuple[str, str]] = [
    ("broken-missing-primary", "primary.md"),
    ("broken-orphan-off-text", "x.off.md"),
    ("broken-no-frontmatter", "main.md"),
    ("broken-bad-yaml", "main.md"),
    ("broken-unknown-key", "main.md"),
    ("broken-missing-key", "main.md"),
    ("broken-subagent-name-mismatch", "wrong.md"),
    ("broken-skill-name-mismatch", "SKILL.md"),
    ("broken-skill-with-allowed-tools", "allowed-tools"),
    ("broken-reserved-skill-name", "SKILL.md"),
    ("broken-skill-missing-file", "SKILL.md"),
    ("broken-invalid-template", "stray-dollar.md"),
]


@pytest.mark.parametrize(("fixture_name", "mentions"), _BROKEN)
def test_broken_fixture_raises_tree_error(fixture_name: str, mentions: str) -> None:
    with pytest.raises(TreeError) as exc_info:
        load_tree(FIXTURES / fixture_name)
    assert mentions in str(exc_info.value)


def test_broken_fixture_directories_are_all_exercised() -> None:
    """Every tests/fixtures/context/broken-* directory has a matching test above."""
    on_disk = {p.name for p in FIXTURES.iterdir() if p.name.startswith("broken-")}
    covered = {name for name, _ in _BROKEN}
    assert on_disk == covered


# --- packaged tree -----------------------------------------------------------


def test_packaged_tree_study_is_a_skill() -> None:
    assert TREE.skill_names == {"study"}
    study = TREE.skill("study")
    assert ".pypsa-app/ inside the project directory is app state" in study.body
    assert "report.md" not in study.body
    assert "Findings" not in study.body
    assert "due figure" not in study.body
    reports = TREE.family("reports")
    assert "edit_report" in reports
    assert "Findings" not in reports
    assert "### <headline>" in reports
    assert "create_report" in reports
    assert "::chart{...}" in reports
    assert "::chart" in study.body


def test_packaged_tree_has_only_the_diagnostician_and_the_bundle_reviewer() -> None:
    assert sorted(s.name for s in TREE.subagents()) == [
        "bundle_reviewer",
        "diagnostician",
    ]


def test_packaged_tree_matches_the_contract_skill_names() -> None:
    assert TREE.skill_names == SKILL_NAMES
    assert STUDY_SKILL in SKILL_NAMES
    assert LOAD_TOOL_NAME == "load_skill"
    check_skill_names(TREE)


def test_mismatched_tree_raises_naming_the_difference() -> None:
    tree = load_tree(FIXTURES / "valid")
    with pytest.raises(RuntimeError, match="study"):
        check_skill_names(tree)


def test_study_skill_has_the_three_stage_headings_in_order() -> None:
    sections = study_sections(TREE.skill("study").body)

    assert tuple(k for k in sections if k) == STUDY_HEADINGS


def test_study_skill_sections_stay_within_their_budgets() -> None:
    sections = study_sections(TREE.skill("study").body)
    budgets = {
        "": 25,
        "## Scoping": 50,
        "## Pre-bundle": 22,
        "## Post-oracle": 45 + 3,  # the trailing .pypsa-app/ clause rides here
    }

    for heading, budget in budgets.items():
        assert sections[heading].count("\n") <= budget, heading


def test_study_skill_names_the_bundle_and_result_verification_tools() -> None:
    sections = study_sections(TREE.skill("study").body)

    pre_bundle = sections["## Pre-bundle"]
    for name in (
        "delegate",
        "write_bundle",
        "check_study",
        "submit_bundle",
    ):
        assert f"`{name}`" in pre_bundle, name
    assert "bundle_reviewer" in pre_bundle
    for name in ("dry_run", "write_file"):
        assert f"`{name}`" not in pre_bundle, name
    for name in ("describe_network", "run_python"):
        assert f"`{name}`" in sections["## Post-oracle"], name


def test_bundle_reviewer_file_names_the_verification_tools() -> None:
    body = TREE.subagent("bundle_reviewer").body

    for name in ("read_file", "get_method", "dry_run"):
        assert f"`{name}`" in body, name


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
    assert "SPECS-BLOCK" in TREE.render("study-specs", specs="SPECS-BLOCK")


def test_study_skill_post_oracle_points_at_one_board_figure() -> None:
    body = TREE.skill("study").body
    start = body.index("Then tell the user the headline numbers plainly.")
    after = body[start : start + 600]
    assert "one card" in after
    assert "no solved network" in after
