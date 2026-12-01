"""The k/threshold regression gate is pure: fixed rows in, result out."""

from __future__ import annotations

from datetime import UTC, datetime

from testbench.batches import TrialRow
from testbench.evals.gate import regression_gate


def _row(
    case: str,
    index: int,
    *,
    passed: bool | None = True,
    status: str = "complete",
    tier: str = "regression",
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
        recorded_at=datetime(2026, 1, 1, tzinfo=UTC),
        status=status,
        passed=passed,
    )


def test_inert_when_k_or_threshold_is_unset() -> None:
    rows = [_row("a", 0, passed=False)]
    for k, threshold in ((None, 0.5), (2, None), (None, None)):
        result = regression_gate(rows, k, threshold)
        assert result.inert
        assert not result.failed


def test_k3_fails_a_case_with_two_of_three_passes() -> None:
    rows = [_row("a", 0), _row("a", 1), _row("a", 2, passed=False)]
    result = regression_gate(rows, 3, 1.0)
    assert (result.passing, result.cases) == (0, 1)
    assert result.failed
    assert not result.inert


def test_share_below_threshold_fails_and_at_threshold_passes() -> None:
    rows = [_row("a", 0), _row("b", 0, passed=False), _row("c", 0), _row("d", 0)]
    assert regression_gate(rows, 1, 0.8).failed
    ok = regression_gate(rows, 1, 0.75)
    assert not ok.failed
    assert (ok.passing, ok.cases) == (3, 4)


def test_cases_with_fewer_than_k_counted_trials_are_short_and_left_out() -> None:
    rows = [
        _row("a", 0),
        _row("a", 1),
        _row("b", 0),
        _row("b", 1, status="infra", passed=None),
        _row("cap", 0, tier="capability", passed=False),
    ]
    result = regression_gate(rows, 2, 1.0)
    assert result.short == ["b"]
    assert (result.passing, result.cases) == (1, 1)
    assert not result.failed


def test_no_gated_cases_does_not_fail() -> None:
    result = regression_gate([_row("a", 0, status="infra", passed=None)], 1, 0.9)
    assert not result.failed
    assert result.cases == 0
