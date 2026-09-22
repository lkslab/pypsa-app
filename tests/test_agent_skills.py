"""The skill registry: descriptions, lookups, and the study-active gate."""

import httpx

from agent.deps import TurnDeps
from agent.interview import CONSULTANT, STUDY
from agent.skills import SKILLS, is_known_skill, skill_descriptions, study_active


def _deps(active_skill: str | None = None) -> TurnDeps:
    return TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=httpx.AsyncClient(),
        active_skill=active_skill,
    )


def test_study_registered_with_interview_study_text() -> None:
    assert "study" in SKILLS
    assert SKILLS["study"].instructions == STUDY


def test_is_known_skill() -> None:
    assert is_known_skill("study") is True
    assert is_known_skill("nope") is False


def test_skill_descriptions_mentions_study_and_slash_command() -> None:
    descriptions = skill_descriptions()
    assert "study" in descriptions
    assert "/study" in descriptions


def test_study_active_true_only_when_flag_set() -> None:
    assert study_active(_deps("study")) is True
    assert study_active(_deps(None)) is False
    assert study_active(_deps("other")) is False


def test_consultant_keeps_identity_and_citation_discipline() -> None:
    assert "PyPSA study consultant" in CONSULTANT
    assert "Retrieval discipline" in CONSULTANT


def test_consultant_drops_figure_guide_and_dispatch_paragraph() -> None:
    assert "Apache ECharts" not in CONSULTANT
    assert "attach_figure" not in CONSULTANT
    assert "promote_network" not in CONSULTANT


def test_study_carries_artifact_procedure() -> None:
    assert "check_artifacts" in STUDY


def test_study_does_not_duplicate_exec_dispatch_guidance() -> None:
    """Dispatch/promote/attach_figure and the figure guide live in
    tools.py's project_instructions exec branch, since those tools are
    visible whenever exec is on, study active or not."""
    assert "Apache ECharts" not in STUDY
    assert "promote_network" not in STUDY


def test_study_names_render_plot_and_create_figure_not_the_embed_syntax() -> None:
    """Validation and Results name the directive tools instead of the old
    attach_figure embed-plus-italic-caption-line convention."""
    assert "render_plot" in STUDY
    assert "create_figure" in STUDY
    assert "attach_figure" not in STUDY
    assert "italic caption" not in STUDY


def test_study_reports_no_title_line_and_session_name() -> None:
    normalized = " ".join(STUDY.split())
    assert "no title line" in normalized
    assert "session's own name" in normalized
