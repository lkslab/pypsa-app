"""The regression gate: pass^k per case, then a threshold on the share."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from testbench.batches import TrialRow

_UNCOUNTED = ("infra", "sim-error")


def counted(row: TrialRow) -> bool:
    """Whether the row's outcome says something about the app."""
    return row.status not in _UNCOUNTED and row.passed is not None


class GateResult(BaseModel):
    inert: bool
    k: int | None = None
    threshold: float | None = None
    passing: int = 0
    cases: int = 0
    short: list[str] = Field(default_factory=list)
    failed: bool = False


def regression_gate(
    rows: list[TrialRow], k: int | None, threshold: float | None
) -> GateResult:
    """A regression case passes when it has at least `k` counted trials and
    all of them pass. Cases with fewer are `short` and leave the share. The
    gate fails when the share is below `threshold`; inert when either is unset."""
    if k is None or threshold is None:
        return GateResult(inert=True, k=k, threshold=threshold)
    cases: dict[str, list[bool]] = {}
    for row in rows:
        if row.tier == "regression" and counted(row):
            cases.setdefault(row.case_name, []).append(bool(row.passed))
        elif row.tier == "regression":
            cases.setdefault(row.case_name, [])
    short = sorted(name for name, o in cases.items() if len(o) < k)
    full = [o for o in cases.values() if len(o) >= k]
    passing = sum(all(o) for o in full)
    failed = bool(full) and passing / len(full) < threshold
    return GateResult(
        inert=False,
        k=k,
        threshold=threshold,
        passing=passing,
        cases=len(full),
        short=short,
        failed=failed,
    )
