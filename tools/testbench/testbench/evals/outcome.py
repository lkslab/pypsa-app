"""Per-interview outcome, its evidence writers and a batch roll-up."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID  # noqa: TC003 - pydantic needs it for the field below

from pydantic import BaseModel, Field

from testbench.client import AppCost, TokenTotals, ToolCall
from testbench.evals.personas import (
    Kind,  # noqa: TC001 - pydantic needs it for the field below
    Tier,  # noqa: TC001 - pydantic needs it for the field below
)
from testbench.evals.retrieval.score import (
    RetrievalScore,  # noqa: TC001 - pydantic needs it for the field below
)
from testbench.evals.sim import (
    Closure,  # noqa: TC001 - pydantic needs it for the field below
)

if TYPE_CHECKING:
    from pathlib import Path

    from testbench.batches import TrialRow
    from testbench.evals.sim import Dialog

Status = Literal["complete", "stalled", "budget", "max-turns", "infra", "sim-error"]
Stage = Literal["scoping", "pre-bundle", "post-oracle"]

_ROLE_LABEL = {"user": "USER", "consultant": "CONSULTANT"}
_DIALOG_SEPARATOR = "\n\n" + "-" * 70 + "\n\n"


class ExpectationResult(BaseModel):
    """One graded expectation. `name` is stable (`stage`, `report`, `charts`,
    `max_charts`, `bundle_verdict`, `run_submitted`, `hidden_asked`, `must_not`)."""

    name: str
    expected: str
    observed: str
    result: Literal["pass", "fail", "skipped", "unknown"]


class RunRecord(BaseModel):
    """One oracle run's outcome (id, terminal status, parsed verdict, wall
    time, and what the app's ledger charged for it)."""

    run_id: UUID
    status: str
    verdict: str | None
    wall_seconds: float
    # Old records only, nothing writes it any more.
    core_hours: float | None = None
    cost: AppCost | None = None
    eur: float | None = None


class CostTotals(BaseModel):
    """A batch's spend against its cap, from the budget ledger."""

    eur: float
    cap_eur: float | None
    exhausted: bool = False


class StudySnapshot(BaseModel):
    """The session's `StudyView` at one stage, boiled down to what a reader needs."""

    stage: str
    # The bundle review's findings as "<target>: <problem>" lines.
    review_findings: list[str] = Field(default_factory=list)
    # None while the bundle has no review.
    dry_run_ok: bool | None = None
    review_current: bool = False

    @classmethod
    def from_study(cls, study: dict[str, Any] | None, stage: str) -> StudySnapshot:
        """The snapshot of a `StudyView` body (None before a study exists)."""
        study = study or {}
        review = study.get("review") or {}
        return cls(
            stage=stage,
            review_findings=[
                f"{finding.get('target')}: {finding.get('problem')}"
                for finding in review.get("findings", [])
            ],
            dry_run_ok=review.get("dry_run_ok"),
            review_current=bool(study.get("review_current")),
        )


class TurnRecord(BaseModel):
    """One exchange as the interview saw it: what the sim sent (or the app's
    own event text on a resume) and what the assistant's stored row holds."""

    index: int
    # None on a resume turn, where the app wakes the session itself.
    user: str | None
    event: str | None = None
    text: str
    status: str
    tool_calls: list[ToolCall] = Field(default_factory=list)
    # The turn's `chart` and `chart-ref` parts, counted.
    charts: int = 0
    report_ids: list[str] = Field(default_factory=list)
    tokens: TokenTotals = Field(default_factory=TokenTotals)
    seconds: float = 0.0


class Metrics(BaseModel):
    """What can be counted about an interview without a model."""

    turns_used: int
    done: bool
    max_turns_hit: bool
    tool_calls: dict[str, int]
    calls_by_agent: dict[str, int]
    tool_errors: int
    error_turns: int
    charts: int
    # `::chart{...}` lines in the Project report; None when it is empty.
    report_charts: int | None = None
    must_not_hits: list[str]
    assistant_chars: int
    tokens: TokenTotals


class Outcome(BaseModel):
    """One interview's full recorded outcome."""

    name: str
    batch: str
    kind: Kind | Literal["retrieval"]
    tier: Tier = "capability"
    # The trial this interview was: its key (see `pins.trial_key`) and index.
    trial_key: str | None = None
    trial_index: int = 0
    key: str
    topic: str | None = None
    country: str | None = None
    # Whether the opener quoted a landing tile's seed sentence.
    seeded: bool = False
    assistant_model: str | None
    session_id: UUID | None
    project_id: UUID | None
    # Every report the session's messages link, in first-seen order.
    report_ids: list[str] = Field(default_factory=list)
    status: Status
    # None for `infra` and `sim-error`; else True when no expectation failed.
    passed: bool | None = None
    expectations: list[ExpectationResult] = Field(default_factory=list)
    error: str | None
    turns_used: int
    bundle_produced: bool = False
    runs: list[RunRecord] = Field(default_factory=list)
    # A run was dispatched to the app; `runs` stays empty under `--until bundle`.
    run_dispatched: bool = False
    # `chart` and `chart-ref` parts over the interview.
    charts: int = 0
    checks: dict[Stage, StudySnapshot | None] = Field(default_factory=dict)
    closure: Closure = "satisfied"
    post_result_turns: int = 0
    wall_seconds: float
    tokens: TokenTotals
    sim_tokens: TokenTotals
    # The ledger charge for the session's assistant calls, None from an
    # older app or a failed read.
    assistant_cost: AppCost | None = None
    # The review and fidelity judges' usage over the interview.
    judge_tokens: TokenTotals = Field(default_factory=TokenTotals)
    metrics: Metrics | None = None
    retrieval: RetrievalScore | None = None
    # The project report the review was posted as, when it was.
    review_report_id: UUID | None = None


class InterviewRow(BaseModel):
    """One interview's line in the batch summary, enough for an index."""

    name: str
    kind: Kind | Literal["retrieval"]
    status: Status
    tier: Tier = "capability"
    passed: bool | None = None
    reused: bool = False
    turns_used: int
    wall_seconds: float
    tokens: TokenTotals
    project_id: UUID | None
    session_id: UUID | None
    report_ids: list[str]
    charts: int
    must_not_hits: int
    error: str | None
    # From the review, when one was written.
    goal_met: bool | None = None
    score: float | None = None
    review_report_id: UUID | None = None


class TierCounts(BaseModel):
    """One tier's trials by result; `sim-error` and `infra` stay out of
    `passed` and `failed`."""

    passed: int = 0
    failed: int = 0
    sim_error: int = 0
    infra: int = 0


class CapsSummary(BaseModel):
    """The per-batch caps and what the batch spent against them."""

    token_cap: int | None = None
    eur_cap: float | None = None
    tokens: int = 0
    eur: float = 0.0


class Summary(BaseModel):
    """One batch's roll-up (per-interview status, counts, token totals)."""

    batch: str
    interviews: dict[str, Status]
    counts: dict[Status, int]
    tokens: TokenTotals
    sim_tokens: TokenTotals
    rows: list[InterviewRow] = Field(default_factory=list)
    tiers: dict[Tier, TierCounts] = Field(default_factory=dict)
    # Set when the batch kept a run-cost ledger.
    cost: CostTotals | None = None
    # Set when the batch ran under `evals run`'s per-batch caps ledger.
    caps: CapsSummary | None = None


def run_cost_eur(outcome: Outcome) -> float | None:
    """What the interview's runs cost, or None when no run was priced."""
    costs = [run.eur for run in outcome.runs if run.eur is not None]
    return sum(costs) if costs else None


def _row(
    outcome: Outcome,
    review: ReviewScores | None = None,
    trial: TrialRow | None = None,
) -> InterviewRow:
    metrics = outcome.metrics
    return InterviewRow(
        tier=trial.tier if trial else outcome.tier,
        passed=trial.passed if trial else None,
        reused=trial.reused if trial else False,
        goal_met=review.goal_met if review else None,
        score=review.mean if review else None,
        review_report_id=outcome.review_report_id,
        name=outcome.name,
        kind=outcome.kind,
        status=outcome.status,
        turns_used=outcome.turns_used,
        wall_seconds=outcome.wall_seconds,
        tokens=outcome.tokens,
        project_id=outcome.project_id,
        session_id=outcome.session_id,
        report_ids=outcome.report_ids,
        charts=outcome.charts,
        must_not_hits=len(metrics.must_not_hits) if metrics else 0,
        error=outcome.error,
    )


class ReviewScores(BaseModel):
    """What the summary keeps of a review: the verdict and the mean score."""

    goal_met: bool
    mean: float


def summarize(
    batch: str,
    outcomes: list[Outcome],
    reviews: dict[str, ReviewScores] | None = None,
    trials: list[TrialRow] | None = None,
) -> Summary:
    """Count statuses and sum tokens across a batch's outcomes; `reviews`,
    keyed by interview name, fills each row's review columns, and `trials`
    (the store's rows) each row's tier, pass and reuse and the per-tier counts."""
    by_name = {trial.interview: trial for trial in trials or []}
    tiers: dict[Tier, TierCounts] = {}
    for trial in trials or []:
        counts_of = tiers.setdefault(trial.tier, TierCounts())  # type: ignore[arg-type]
        if trial.status == "sim-error":
            counts_of.sim_error += 1
        elif trial.status == "infra":
            counts_of.infra += 1
        elif trial.passed:
            counts_of.passed += 1
        elif trial.passed is False:
            counts_of.failed += 1
    interviews = {outcome.name: outcome.status for outcome in outcomes}
    counts: dict[Status, int] = {}
    tokens = TokenTotals()
    sim_tokens = TokenTotals()
    for outcome in outcomes:
        counts[outcome.status] = counts.get(outcome.status, 0) + 1
        tokens = tokens + outcome.tokens
        sim_tokens = sim_tokens + outcome.sim_tokens
    return Summary(
        batch=batch,
        interviews=interviews,
        counts=counts,
        tokens=tokens,
        sim_tokens=sim_tokens,
        tiers=tiers,
        rows=[
            _row(outcome, (reviews or {}).get(outcome.name), by_name.get(outcome.name))
            for outcome in outcomes
        ],
    )


def write_outcome(dir: Path, outcome: Outcome) -> None:  # noqa: A002 - interface-fixed name
    (dir / "outcome.json").write_text(outcome.model_dump_json(indent=2) + "\n")


def write_dialog(dir: Path, dialog: Dialog) -> None:  # noqa: A002 - interface-fixed name
    blocks = [f"{_ROLE_LABEL[role]}: {text}" for role, text in dialog]
    content = _DIALOG_SEPARATOR.join(blocks)
    (dir / "dialog.txt").write_text(content + "\n" if content else "")


def write_turns(dir: Path, turns: list[TurnRecord]) -> None:  # noqa: A002 - interface-fixed name
    """`dialog.jsonl`: one `TurnRecord` per line, the review's input."""
    lines = [turn.model_dump_json() for turn in turns]
    (dir / "dialog.jsonl").write_text("\n".join(lines) + "\n" if lines else "")


def read_turns(dir: Path) -> list[TurnRecord]:  # noqa: A002 - interface-fixed name
    path = dir / "dialog.jsonl"
    if not path.is_file():
        return []
    return [
        TurnRecord.model_validate(json.loads(line))
        for line in path.read_text().splitlines()
        if line.strip()
    ]


def write_summary(dir: Path, summary: Summary) -> None:  # noqa: A002 - interface-fixed name
    (dir / "summary.json").write_text(summary.model_dump_json(indent=2) + "\n")


def read_outcomes(batch_dir: Path) -> list[Outcome]:
    """Every interview's `outcome.json` under a batch directory, by name."""
    outcomes = [
        Outcome.model_validate(json.loads(path.read_text()))
        for path in sorted(batch_dir.glob("*/outcome.json"))
    ]
    return sorted(outcomes, key=lambda o: o.name)
