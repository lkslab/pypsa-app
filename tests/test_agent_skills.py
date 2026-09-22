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
    """The general dispatch/attach_figure workflow narration (git status
    first, snakemake vs. run_config, etc.) lives in tools.py's
    project_instructions exec branch, since those tools are visible
    whenever exec is on, study active or not. STUDY may still name
    promote_network for the one step its own Results flow needs."""
    assert "Apache ECharts" not in STUDY


def test_study_results_flow_promotes_the_run_before_charting() -> None:
    """A run's solved output only becomes a network -- what
    render_plot/create_figure actually draw from -- through
    promote_network, which also records the source run id; naming that
    step keeps Results flow truthful about where a figure's network comes
    from."""
    normalized = " ".join(STUDY.split())
    assert "`promote_network`" in normalized
    assert "passing the run id" in normalized
    assert "networks=[...]" in normalized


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
