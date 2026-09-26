"""The skill registry: descriptions, lookups, and the study-active gate."""

import httpx

from agent.deps import TurnDeps
from agent.interview import CONSULTANT, STUDY
from agent.playground_text import PLAYGROUND
from agent.skills import (
    PLAYGROUND_SKILL,
    SKILLS,
    STUDY_SKILL,
    is_known_skill,
    is_transition,
    playground_active,
    skill_descriptions,
    skill_targets,
    study_active,
)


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


def test_playground_registered_with_its_method_text() -> None:
    assert SKILLS[PLAYGROUND_SKILL].instructions == PLAYGROUND
    assert "/playground" in SKILLS[PLAYGROUND_SKILL].description


def test_is_known_skill() -> None:
    assert is_known_skill("study") is True
    assert is_known_skill("playground") is True
    assert is_known_skill("nope") is False


def test_skill_targets_follow_the_transition_table() -> None:
    """No skill may enter either; the playground may enter the study or
    return to none; the study is left only by the app's handover."""
    assert skill_targets(None) == [STUDY_SKILL, PLAYGROUND_SKILL]
    assert skill_targets(PLAYGROUND_SKILL) == [STUDY_SKILL, None]
    assert skill_targets(STUDY_SKILL) == []
    assert skill_targets("other") == []


def test_is_transition_allows_staying_put_and_refuses_leaving_the_study() -> None:
    assert is_transition(None, PLAYGROUND_SKILL) is True
    assert is_transition(PLAYGROUND_SKILL, None) is True
    assert is_transition(STUDY_SKILL, STUDY_SKILL) is True
    assert is_transition(STUDY_SKILL, None) is False
    assert is_transition(STUDY_SKILL, PLAYGROUND_SKILL) is False
    assert is_transition(None, "nope") is False


def test_playground_active_true_only_when_flag_set() -> None:
    assert playground_active(_deps("playground")) is True
    assert playground_active(_deps("study")) is False
    assert playground_active(_deps(None)) is False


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
    assert "never from memory" in CONSULTANT


def test_consultant_drops_figure_guide_and_dispatch_paragraph() -> None:
    assert "Apache ECharts" not in CONSULTANT
    assert "attach_figure" not in CONSULTANT
    assert "promote_network" not in CONSULTANT


def test_study_carries_artifact_procedure() -> None:
    assert "check_specs" in STUDY


def test_study_does_not_duplicate_exec_dispatch_guidance() -> None:
    """The ECharts figure contract is the results analyst's instruction text
    (`agent.results_analyst`), never part of the study method."""
    assert "Apache ECharts" not in STUDY
