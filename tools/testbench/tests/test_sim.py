"""Tests for the simulated user - persona building, closure draws, prompts."""

from __future__ import annotations

import random
from typing import TYPE_CHECKING

import pytest
from pydantic_ai.messages import ModelResponse, TextPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel

from testbench.config import BenchConfig
from testbench.evals.personas import Persona
from testbench.evals.sim import (
    Closure,
    SimUser,
    assign_closure,
    build_persona,
    build_prompt,
    is_confirmed,
    is_done,
)

if TYPE_CHECKING:
    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models.function import AgentInfo


def _cand(**overrides: object) -> Persona:
    defaults: dict[str, object] = {
        "kind": "study",
        "topic": "capacity-expansion",
        "country": "FR",
        "situation": "  You plan   the  grid.  ",
        "opener": "What should we build?",
        "hidden_details": ["detail one", "detail two"],
    }
    defaults.update(overrides)
    return Persona.model_validate(defaults)


def _config() -> BenchConfig:
    return BenchConfig(sim_api_key="test-key")


# ── build_persona ────────────────────────────────────────────────────────────


def test_persona_contains_situation_opener_hidden_bullets_and_done_rule() -> None:
    cand = _cand()
    persona = build_persona(cand, "satisfied", 0)
    assert "You plan the grid." in persona
    assert "What should we build?" in persona
    assert "- detail one" in persona
    assert "- detail two" in persona
    assert (
        "When the consultant has presented the study's results and you have what\n"
        "  you need, reply with the single word DONE." in persona
    )


@pytest.mark.parametrize(
    ("closure", "expected"),
    [
        ("satisfied", "if they answer your question, you are done."),
        ("rerun-replace", "REDO the study"),
        ("rerun-compare", "IN COMPARISON to the first result"),
    ],
)
def test_persona_carries_the_matching_closure_block(
    closure: Closure, expected: str
) -> None:
    persona = build_persona(_cand(), closure, 0)
    assert expected in persona


def test_persona_explore_block_carries_n_explore() -> None:
    persona = build_persona(_cand(), "explore", 2)
    assert "ask for 2 more\nthing(s)" in persona
    assert "After your 2\nextra ask(s)" in persona


def test_persona_scripted_block_carries_the_followup() -> None:
    cand = _cand(followup="  Ask for   one variant.  ")
    persona = build_persona(cand, "scripted", 0)
    assert "Ask for one variant." in persona
    assert "do NOT sign off yet" in persona


def test_persona_has_no_data_block() -> None:
    persona = build_persona(_cand(), "satisfied", 0)
    assert "You HAVE a data file" not in persona


# ── assign_closure ───────────────────────────────────────────────────────────


def test_assign_closure_is_deterministic_for_a_seeded_random() -> None:
    cand = _cand()
    first = assign_closure(cand, random.Random(42))
    second = assign_closure(cand, random.Random(42))
    assert first == second


def test_assign_closure_is_scripted_whenever_followup_is_set() -> None:
    cand = _cand(followup="do the thing")
    for seed in range(20):
        assert assign_closure(cand, random.Random(seed)) == ("scripted", 0)


def test_assign_closure_covers_all_four_unscripted_closures_over_200_draws() -> None:
    cand = _cand()
    seen: set[Closure] = set()
    for seed in range(200):
        closure, n_explore = assign_closure(cand, random.Random(seed))
        seen.add(closure)
        if closure == "explore":
            assert 1 <= n_explore <= 3
        else:
            assert n_explore == 0
    assert seen == {"satisfied", "explore", "rerun-replace", "rerun-compare"}


# ── build_prompt ──────────────────────────────────────────────────────────────


def test_build_prompt_for_empty_dialog() -> None:
    assert (
        build_prompt([]) == "Open the conversation with your first message as the user."
    )


def test_build_prompt_for_two_entry_dialog() -> None:
    dialog = [("consultant", "How can I help?"), ("user", "I need a study.")]
    assert build_prompt(dialog) == (
        "Conversation so far:\n\n"
        "CONSULTANT: How can I help?\n\n"
        "YOU: I need a study.\n\n"
        "Write your next reply as the user (just the reply text)."
    )


# ── is_confirmed / is_done ────────────────────────────────────────────────────


@pytest.mark.parametrize("text", ["CONFIRMED", "CONFIRMED. Go ahead."])
def test_is_confirmed_accepts(text: str) -> None:
    assert is_confirmed(text) is True


def test_is_confirmed_rejects_a_sentence_that_merely_mentions_confirmation() -> None:
    assert is_confirmed("I am not confirmed yet") is False


def test_is_done_accepts_done_only_as_its_own_line() -> None:
    assert is_done("DONE") is True
    assert is_done("Some text\nDONE\n") is True


def test_is_done_rejects_done_as_part_of_a_longer_line() -> None:
    assert is_done("I'm DONE now") is False


# ── SimUser.reply over a FunctionModel ────────────────────────────────────────


def _echo_length(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
    last = messages[-1]
    prompt = next(p for p in last.parts if isinstance(p, UserPromptPart))
    return ModelResponse(parts=[TextPart(content=f"len={len(str(prompt.content))}")])


async def test_reply_echoes_prompt_length_returns_tokens_and_sends_persona() -> None:
    seen_instructions: list[str | None] = []

    def function(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen_instructions.append(info.instructions)
        return _echo_length(messages, info)

    model = FunctionModel(function)
    sim = SimUser(_config(), model=model)
    persona = "YOU ARE THE PERSONA"
    prompt = build_prompt([])

    result = await sim.reply(persona, [])

    assert result.text == f"len={len(prompt)}"
    assert result.tokens.input > 0
    assert result.tokens.output > 0
    assert seen_instructions == [persona]
