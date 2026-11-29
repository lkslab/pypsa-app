"""Tests for Outcome, Summary and their file writers."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import uuid4

from testbench.client import TokenTotals
from testbench.evals.outcome import (
    CheckRecord,
    Outcome,
    RunRecord,
    Status,
    run_cost_eur,
    write_dialog,
    write_outcome,
    write_summary,
)
from testbench.evals.outcome import summarize as _summarize

if TYPE_CHECKING:
    from pathlib import Path


def _outcome(**overrides: Any) -> Outcome:
    defaults: dict[str, Any] = {
        "name": "batch-topic-fr",
        "batch": "batch",
        "kind": "study",
        "key": "topic",
        "topic": "topic",
        "country": "FR",
        "assistant_model": None,
        "session_id": uuid4(),
        "project_id": uuid4(),
        "status": "complete",
        "error": None,
        "turns_used": 3,
        "bundle_produced": True,
        "runs": [
            RunRecord(
                run_id=uuid4(), status="complete", verdict="pass", wall_seconds=1.5
            )
        ],
        "figures": ["fig-1"],
        "checks": {
            "scoping": CheckRecord(passed=True, specs=[]),
            "pre-bundle": CheckRecord(passed=True, specs=[]),
            "post-oracle": CheckRecord(passed=True, specs=[]),
        },
        "closure": "satisfied",
        "post_result_turns": 1,
        "wall_seconds": 12.3,
        "tokens": TokenTotals(input=100, output=50),
        "sim_tokens": TokenTotals(input=10, output=5),
    }
    defaults.update(overrides)
    return Outcome.model_validate(defaults)


# ── summarize ─────────────────────────────────────────────────────────────────


def test_summarize_counts_statuses_and_sums_tokens() -> None:
    outcomes = [
        _outcome(name="a", status="complete", tokens=TokenTotals(input=100, output=50)),
        _outcome(name="b", status="complete", tokens=TokenTotals(input=10, output=5)),
        _outcome(name="c", status="stalled", tokens=TokenTotals(input=1, output=1)),
    ]
    summary = _summarize("batch", outcomes)

    assert summary.batch == "batch"
    assert summary.interviews == {"a": "complete", "b": "complete", "c": "stalled"}
    assert summary.counts == {"complete": 2, "stalled": 1}
    assert summary.tokens == TokenTotals(input=111, output=56)


def test_summarize_sums_sim_tokens_too() -> None:
    outcomes = [
        _outcome(name="a", sim_tokens=TokenTotals(input=10, output=5)),
        _outcome(name="b", sim_tokens=TokenTotals(input=1, output=1)),
    ]
    summary = _summarize("batch", outcomes)
    assert summary.sim_tokens == TokenTotals(input=11, output=6)


def test_summarize_empty_outcomes_gives_empty_counts_and_zero_tokens() -> None:
    summary = _summarize("batch", [])
    assert summary.interviews == {}
    assert summary.counts == {}
    assert summary.tokens == TokenTotals()
    assert summary.sim_tokens == TokenTotals()


# ── write_outcome / write_summary ────────────────────────────────────────────


def test_write_outcome_writes_valid_json_round_tripping_the_model(
    tmp_path: Path,
) -> None:
    outcome = _outcome()
    write_outcome(tmp_path, outcome)
    written = (tmp_path / "outcome.json").read_text()
    assert Outcome.model_validate_json(written) == outcome


def test_write_summary_writes_valid_json_round_tripping_the_model(
    tmp_path: Path,
) -> None:
    from testbench.evals.outcome import Summary

    summary = Summary(
        batch="batch",
        interviews={"a": "complete"},
        counts={"complete": 1},
        tokens=TokenTotals(),
        sim_tokens=TokenTotals(),
    )
    write_summary(tmp_path, summary)
    written = (tmp_path / "summary.json").read_text()
    assert Summary.model_validate_json(written) == summary


# ── write_dialog ──────────────────────────────────────────────────────────────


def test_write_dialog_renders_user_and_consultant_blocks(tmp_path: Path) -> None:
    dialog = [
        ("user", "What should we build?"),
        ("consultant", "Let's scope your study.\n[tool: submit_bundle]"),
    ]
    write_dialog(tmp_path, dialog)
    content = (tmp_path / "dialog.txt").read_text()

    assert content.startswith("USER: What should we build?")
    assert "CONSULTANT: Let's scope your study.\n[tool: submit_bundle]" in content
    lines = content.split("\n\n")
    assert any(line.strip("-\n") == "" and set(line.strip()) == {"-"} for line in lines)


def test_write_dialog_of_empty_dialog_writes_empty_file(tmp_path: Path) -> None:
    write_dialog(tmp_path, [])
    assert (tmp_path / "dialog.txt").read_text() == ""


def test_status_literal_covers_all_five_values() -> None:
    values: tuple[Status, ...] = ("complete", "stalled", "budget", "max-turns", "infra")
    for value in values:
        _outcome(status=value)


# ── run_cost_eur ──────────────────────────────────────────────────────────────


def _priced(eur: float | None) -> RunRecord:
    return RunRecord(
        run_id=uuid4(), status="complete", verdict="pass", wall_seconds=1.0, eur=eur
    )


def test_run_cost_eur_sums_the_priced_runs() -> None:
    outcome = _outcome(runs=[_priced(1.5), _priced(None), _priced(2.0)])
    assert run_cost_eur(outcome) == 3.5


def test_run_cost_eur_is_none_without_a_priced_run() -> None:
    assert run_cost_eur(_outcome(runs=[_priced(None)])) is None
    assert run_cost_eur(_outcome(runs=[])) is None
