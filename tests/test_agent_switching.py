"""The primary agents of the context tree and the switches between them."""

from agent.context import TREE
from agent.switching import (
    DEFAULT_AGENT,
    PLAYGROUND_AGENT,
    STUDY_AGENT,
    agent_options,
    agent_targets,
    is_known_agent,
    is_switch,
    stored_agent,
)
from tests.helpers.prompts import CONSULTANT, STUDY


def test_the_tree_carries_bob_as_default_the_study_and_the_playground() -> None:
    assert DEFAULT_AGENT == "bob"
    assert [spec.name for spec in TREE.primaries()] == ["bob", "playground", "study"]
    assert "/playground" in TREE.primary(PLAYGROUND_AGENT).description
    assert "/study" in TREE.primary(STUDY_AGENT).description


def test_is_known_agent() -> None:
    assert is_known_agent("bob") is True
    assert is_known_agent("study") is True
    assert is_known_agent("playground") is True
    assert is_known_agent("scoper") is False, "a nested agent is no switch target"
    assert is_known_agent("nope") is False


def test_bob_is_stored_as_null() -> None:
    assert stored_agent("bob") is None
    assert stored_agent("study") == "study"


def test_agent_targets_follow_the_switch_table() -> None:
    """Bob may enter either; the playground may enter the study or return to
    Bob; the study is left only by the app's handover."""
    assert agent_targets(None) == [STUDY_AGENT, PLAYGROUND_AGENT]
    assert agent_targets(PLAYGROUND_AGENT) == [STUDY_AGENT, None]
    assert agent_targets(STUDY_AGENT) == []
    assert agent_targets("other") == []


def test_agent_options_name_the_targets() -> None:
    assert [o.name for o in agent_options(None)] == ["study", "playground"]
    assert [o.name for o in agent_options(PLAYGROUND_AGENT)] == ["study", "bob"]
    assert agent_options(STUDY_AGENT) == []


def test_is_switch_allows_staying_put_and_refuses_leaving_the_study() -> None:
    assert is_switch(None, PLAYGROUND_AGENT) is True
    assert is_switch(PLAYGROUND_AGENT, None) is True
    assert is_switch(STUDY_AGENT, STUDY_AGENT) is True
    assert is_switch(STUDY_AGENT, None) is False
    assert is_switch(STUDY_AGENT, PLAYGROUND_AGENT) is False
    assert is_switch(None, "nope") is False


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
