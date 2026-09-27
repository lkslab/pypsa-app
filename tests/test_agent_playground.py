"""The playground handover note: what a session leaves for its next agent.

Pins the wording the consultant and Bob read, the recovery of toy models
from stored tool calls when the model gave no summary, and the concept to
topic suggestion.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pypsa_app.backend.models import AgentMessage, AgentSession
from pypsa_app.backend.services.agent.playground import (
    PlaygroundSummary,
    chosen_topic,
    explored_toy_models,
    handover_note,
    suggest_topic,
)

FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"


def _session(*calls: tuple[str, dict[str, str]]) -> AgentSession:
    session = AgentSession(name="chat", active_agent="playground")
    parts = [
        {"type": "tool-call", "id": f"c{i}", "name": name, "args": args}
        for i, (name, args) in enumerate(calls)
    ]
    session.messages = [
        AgentMessage(
            role="assistant", parts={"version": 1, "parts": parts}, status="complete"
        )
    ]
    return session


@pytest.fixture(autouse=True)
def _fixture_knowledge(monkeypatch: pytest.MonkeyPatch) -> None:
    from pypsa_app.backend import settings as settings_module

    monkeypatch.setattr(settings_module, "KNOWLEDGE_ROOT", FIXTURE_ROOT)


def test_explored_toy_models_reads_the_stored_calls_first_seen_first() -> None:
    session = _session(
        ("open_toy_model", {"slug": "merit-order-dispatch"}),
        ("list_toy_models", {}),
        (
            "show_toy_figure",
            {"slug": "merit-order-dispatch", "figure_id": "price_series"},
        ),
        ("read_toy_code", {"slug": "storage-arbitrage"}),
    )
    assert explored_toy_models(session) == ["merit-order-dispatch", "storage-arbitrage"]


def test_suggest_topic_takes_the_most_frequent_mapped_concept() -> None:
    assert suggest_topic(["merit-order", "storage", "battery"]) == "storage-dispatch"
    assert suggest_topic(["kirchhoff"]) is None
    assert suggest_topic([]) is None


def test_the_study_note_carries_the_models_summary_and_topic() -> None:
    note = handover_note(
        _session(),
        "study",
        PlaygroundSummary(
            concepts=("merit-order", "marginal-price"),
            toy_models=("merit-order-dispatch",),
            suggested_topic="alpha",
        ),
    )
    shown, context = note.split("\n")
    # The chat shows the first line only; the rest is the consultant's.
    assert shown == "Playground closed, study started."
    assert context == (
        "The user explored merit-order, marginal-price on toy models "
        "(merit-order-dispatch). They now want to model their own case. "
        "Suggested topic for scope_question: topic_id='alpha'. "
        "Build on what they already understand; do not re-explain it."
    )


def test_a_suggested_topic_that_is_no_card_goes_through_the_concept_map() -> None:
    """The model passing a concept (redispatch) or toy name for the topic gets
    the card that concept maps to, then the session's concepts' pick."""
    assert chosen_topic("alpha") == "alpha"
    assert chosen_topic("redispatch") == "locational-electricity-markets"
    assert chosen_topic("no-such-card", ["storage", "battery"]) == "storage-dispatch"
    assert chosen_topic("no-such-card") is None
    assert chosen_topic(None, ["kirchhoff"]) is None


def test_a_suggested_topic_is_taken_unchecked_without_a_knowledge_tree(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from pypsa_app.backend import settings as settings_module

    monkeypatch.setattr(settings_module, "KNOWLEDGE_ROOT", tmp_path)

    assert chosen_topic("anything") == "anything"


def test_a_slash_command_exit_recovers_models_and_concepts_from_the_index() -> None:
    session = _session(("open_toy_model", {"slug": "storage-arbitrage"}))

    note = handover_note(session, "study", None)

    assert "on toy models (storage-arbitrage)" in note
    assert "explored storage, arbitrage" in note
    assert "topic_id='storage-dispatch'" in note


def test_the_main_mode_note_names_the_main_agent() -> None:
    note = handover_note(_session(), None, None)

    shown, context = note.split("\n")
    assert shown == "Playground closed, back to the project's networks."
    assert context.startswith(
        "The user explored PyPSA basics on toy models (none opened)."
    )
    assert "handled by the main agent" in note
    assert "topic_id" not in note
