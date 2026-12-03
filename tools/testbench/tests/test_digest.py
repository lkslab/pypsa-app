"""The digest builder is pure: fixed rows in, text out."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from testbench.batches import TrialRow
from testbench.evals import digest
from testbench.evals import digest as digest_module
from testbench.evals.digest import aa_split, interval
from testbench.evals.gate import GateResult, regression_gate
from testbench.evals.outcome import ExpectationResult
from testbench.evals.report import BatchManifest, CommitDrift

if TYPE_CHECKING:
    import pytest

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _manifest() -> BatchManifest:
    return BatchManifest(
        batch="b1",
        started_at=_T0,
        app_commit="abc123",
        assistant_model="asst-1",
        sim_model="sim-1",
        judge_model="judge-1",
        testbench_version="tb-1",
    )


def build(
    manifest: BatchManifest, rows: list[TrialRow], gate: GateResult | None = None
) -> str:
    return digest_module.build(
        manifest, rows, gate or regression_gate(rows, None, None)
    )


def _row(
    case: str,
    index: int = 0,
    *,
    passed: bool | None = True,
    status: str = "complete",
    tier: str = "capability",
    failed: tuple[str, ...] = (),
    cost: float | None = None,
    reused: bool = False,
) -> TrialRow:
    return TrialRow(
        batch="b1",
        interview=f"{case}-{index}",
        case_name=case,
        kind="study",
        tier=tier,
        trial_index=index,
        trial_id=f"{case}-{index}",
        trial_key=None,
        origin_batch="b1",
        recorded_at=_T0,
        status=status,
        passed=passed,
        expectations=[
            ExpectationResult(name=n, expected="x", observed="y", result="fail")
            for n in failed
        ],
        reused=reused,
        cost_eur=cost,
    )


def test_interval_is_deterministic_and_brackets_the_rate() -> None:
    groups = [[True, True], [True, False], [False, False]]

    def rate(xs: list[bool]) -> float | None:
        return sum(xs) / len(xs) if xs else None

    first = interval(groups, rate, seed=7)
    assert first == interval(groups, rate, seed=7)
    assert first is not None
    low, high = first
    assert 0 <= low <= 0.5 <= high <= 1


def test_interval_of_no_groups_is_none() -> None:
    assert interval([], lambda xs: 1.0, seed=1) is None


def test_build_is_deterministic_and_has_header_tiers_and_table() -> None:
    rows = [_row("a"), _row("b", passed=False, failed=("charts",))]
    text = build(_manifest(), rows)
    assert text == build(_manifest(), rows)
    assert "app_commit=abc123" in text
    assert "assistant_model=asst-1" in text
    assert "trials: 2" in text
    assert "## capability" in text
    assert "pass rate: 50%" in text
    assert "| b | capability | 1 | 0 | charts |" in text


def test_pass_k_counts_cases_whose_trials_all_passed() -> None:
    rows = [
        _row("a", 0),
        _row("a", 1),
        _row("b", 0),
        _row("b", 1, passed=False),
        _row("c", 0),
    ]
    text = build(_manifest(), rows)
    assert "pass^k: 50% of 2 cases with more than one trial" in text
    assert "- a: pass^2 yes" in text
    assert "- b: pass^2 no" in text
    assert "- c:" not in text


def test_sim_error_and_infra_are_counted_apart_and_excluded_from_rates() -> None:
    rows = [
        _row("a"),
        _row("b", passed=None, status="sim-error"),
        _row("c", passed=None, status="infra"),
        _row("d", passed=None, status="infra"),
    ]
    text = build(_manifest(), rows)
    assert "pass rate: 100% [100%-100%] (1/1 counted)" in text
    assert "sim-error: 1" in text
    assert "infra: 2" in text


def test_cost_per_pass_sums_known_costs_or_is_na() -> None:
    priced = build(_manifest(), [_row("a", cost=1.0), _row("b", cost=2.0)])
    assert "cost per pass: 1.50 EUR" in priced
    assert "cost per pass: n/a" in build(_manifest(), [_row("a")])


def test_tiers_are_reported_apart() -> None:
    rows = [_row("a", tier="regression"), _row("b", passed=False)]
    text = build(_manifest(), rows)
    regression = text.split("## regression")[1].split("## capability")[0]
    assert "pass rate: 100%" in regression
    assert "pass rate: 0%" in text.split("## capability")[1]


def _many() -> list[TrialRow]:
    rows = [_row(f"pass-{i:02d}") for i in range(20)]
    rows += [
        _row(f"fail-{i:02d}", passed=False, failed=("charts", "report"))
        for i in range(10)
    ]
    return rows


def test_shrink_step_one_turns_failed_names_into_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    full = build(_manifest(), _many())
    assert "charts, report" in full
    monkeypatch.setattr(digest, "BUDGET", len(full) - 1)
    text = build(_manifest(), _many())
    assert "charts, report" not in text
    assert "| fail-00 | capability | 1 | 0 | 2 failed |" in text
    assert "pass-00" in text


def test_shrink_step_two_drops_passing_cases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(digest, "BUDGET", 1)
    probe = build(_manifest(), _many())
    assert "pass-00" not in probe
    # find a budget where only step 1 is not enough but step 2 is
    monkeypatch.setattr(digest, "BUDGET", 10_000)
    sizes = []
    for budget in range(600, 3000, 25):
        monkeypatch.setattr(digest, "BUDGET", budget)
        text = build(_manifest(), _many())
        sizes.append(("pass-00" in text, "fail-09" in text, "more case" in text))
    assert (False, True, False) in sizes


def test_shrink_step_three_cuts_the_table_with_a_marker_and_keeps_totals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(digest, "BUDGET", 700)
    text = build(_manifest(), _many())
    assert "more cases cut" in text
    assert "pass-00" not in text
    assert "app_commit=abc123" in text
    assert "## capability" in text
    assert "pass rate: 67%" in text
    assert "trials: 30" in text


def test_reused_rows_are_marked() -> None:
    text = build(_manifest(), [_row("a", reused=True)])
    assert "| a | capability | 1 | 1 |  | reused |" in text


def test_head_names_the_unpriced_models_or_says_none() -> None:
    from testbench.evals.pricing import ModelPrice

    manifest = _manifest()
    assert "unpriced: judge-1, sim-1" in build(manifest, [_row("a")])

    price = ModelPrice(input=1, output=1, cache_read=1, cache_write=1)
    manifest.prices = {"sim-1": price}
    assert "unpriced: judge-1" in build(manifest, [_row("a")])

    manifest.prices["judge-1"] = price
    assert "unpriced: none" in build(manifest, [_row("a")])


def test_unpriced_line_unions_app_reported_names_and_a_missing_judge_rate() -> None:
    from testbench.evals.pricing import CostParts, ModelPrice

    price = ModelPrice(input=1, output=1, cache_read=1, cache_write=1)
    manifest = _manifest()
    manifest.prices = {"sim-1": price}
    rows = [
        _row("a").model_copy(update={"cost_parts": CostParts(unpriced=["gpt-x"])}),
        _row("b", reused=True).model_copy(
            update={"cost_parts": CostParts(unpriced=["backend-a", "gpt-x"])}
        ),
        _row("c"),
    ]
    assert "unpriced: backend-a, gpt-x, judge-1" in build(manifest, rows)


def _aa_rows() -> list[TrialRow]:
    # Odd trial indexes (half A) all pass, even ones (half B) split.
    return [
        _row("a", 0, passed=False),
        _row("a", 1),
        _row("a", 2),
        _row("a", 3),
        _row("b", 0, passed=False),
        _row("b", 1),
        _row("b", 2, passed=False),
        _row("b", 3),
        _row("b", 4, status="infra", passed=None),
    ]


def test_aa_split_assigns_odd_indexes_to_a_and_even_to_b() -> None:
    split = aa_split(_aa_rows(), seed=1)
    assert split is not None
    assert (split.n_a, split.n_b) == (4, 4)
    assert split.rate_a == 1.0
    assert split.rate_b == 0.25
    assert split.diff == 0.75


def test_aa_split_interval_is_deterministic_for_a_seed() -> None:
    first = aa_split(_aa_rows(), seed=7)
    again = aa_split(_aa_rows(), seed=7)
    assert first is not None
    assert first == again
    assert first.interval is not None
    low, high = first.interval
    assert low <= first.diff <= high


def test_aa_split_is_none_without_counted_trials_in_both_halves() -> None:
    assert aa_split([_row("a", 0)], seed=1) is None


def test_build_adds_the_aa_section_only_for_an_aa_manifest() -> None:
    manifest = _manifest()
    assert "## A/A" not in build(manifest, _aa_rows())
    manifest.aa = True
    text = build(manifest, _aa_rows())
    assert "## A/A" in text
    assert "noise floor" in text
    assert "half A" in text


def test_gate_head_line_is_inert_or_names_the_share() -> None:
    rows = [
        _row("a", 0, tier="regression"),
        _row("b", 0, tier="regression", passed=False),
    ]
    assert "gate: inert (k or threshold unset)" in build(_manifest(), rows)
    text = build(_manifest(), rows, regression_gate(rows, 1, 0.8))
    assert "gate: 1/2 cases pass^1 (50%) below threshold 80%: failed" in text


def test_drift_head_line_names_both_commits() -> None:
    manifest = _manifest()
    assert "commit drift" not in build(manifest, [_row("a", 0)])
    manifest.commit_drift = CommitDrift(pinned="abc123", seen="def456")
    assert "commit drift: abc123 -> def456" in build(manifest, [_row("a", 0)])
