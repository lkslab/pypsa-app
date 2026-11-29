"""The digest builder is pure: fixed rows in, text out."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING

from testbench.batches import TrialRow
from testbench.evals import digest
from testbench.evals.digest import build, interval
from testbench.evals.outcome import ExpectationResult
from testbench.evals.report import BatchManifest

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
