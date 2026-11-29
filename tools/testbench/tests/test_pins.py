"""The pin set resolution and the trial key."""

from __future__ import annotations

import pytest

from testbench.evals.personas import load_personas
from testbench.evals.pins import Pins, commit_from_version, resolve_pins, trial_key

_PINS = Pins(
    app_commit="abc",
    assistant_model="a-model",
    sim_model="s-model",
    judge_model="j-model",
    testbench_version="v1",
)


def test_key_is_stable() -> None:
    persona = load_personas()[0]
    assert trial_key(persona, _PINS, 0) == trial_key(persona.model_copy(), _PINS, 0)


@pytest.mark.parametrize("field", list(Pins.model_fields))
def test_key_changes_with_each_pin(field: str) -> None:
    persona = load_personas()[0]
    other = _PINS.model_copy(update={field: "changed"})
    assert trial_key(persona, other, 0) != trial_key(persona, _PINS, 0)


def test_key_changes_with_index_and_persona() -> None:
    first, second = load_personas()[:2]
    assert trial_key(first, _PINS, 0) != trial_key(first, _PINS, 1)
    assert trial_key(first, _PINS, 0) != trial_key(second, _PINS, 0)


def test_commit_from_version() -> None:
    assert commit_from_version("1.2.3.dev4+g1a2b3c4.d20260101") == "1a2b3c4"
    assert commit_from_version("1.2.3") == "1.2.3"
    assert commit_from_version(None) is None


def _resolve(**over: object) -> Pins:
    args: dict[str, object] = {
        "version": {"version": "1.0+gdead", "agent_models": ["m0", "m1"]},
        "app_commit_flag": None,
        "checkout_sha": None,
        "assistant_model_flag": None,
        "settings_model": None,
        "sim_model": "sim",
        "judge_model": None,
    }
    return resolve_pins(**{**args, **over})  # type: ignore[arg-type]


def test_resolve_falls_through_the_sources() -> None:
    pins = _resolve()
    assert (pins.app_commit, pins.assistant_model) == ("dead", "m0")
    assert pins.judge_model == "sim"
    pins = _resolve(checkout_sha="c", settings_model="s")
    assert (pins.app_commit, pins.assistant_model) == ("c", "s")
    pins = _resolve(
        checkout_sha="c",
        app_commit_flag="f",
        settings_model="s",
        assistant_model_flag="g",
        judge_model="j",
    )
    assert (pins.app_commit, pins.assistant_model, pins.judge_model) == ("f", "g", "j")
