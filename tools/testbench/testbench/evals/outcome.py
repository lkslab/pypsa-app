"""Per-interview outcome, its evidence writers and a batch roll-up."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Literal
from uuid import UUID  # noqa: TC003 - pydantic needs it for the field below

from pydantic import BaseModel, Field

from testbench.client import TokenTotals, ToolCall
from testbench.evals.personas import (
    Kind,  # noqa: TC001 - pydantic needs it for the field below
)
from testbench.evals.sim import (
    Closure,  # noqa: TC001 - pydantic needs it for the field below
)

if TYPE_CHECKING:
    from pathlib import Path

    from testbench.evals.sim import Dialog

Status = Literal["complete", "stalled", "budget", "max-turns", "infra"]
Stage = Literal["scoping", "pre-bundle", "post-oracle"]

_ROLE_LABEL = {"user": "USER", "consultant": "CONSULTANT"}
_DIALOG_SEPARATOR = "\n\n" + "-" * 70 + "\n\n"


class RunRecord(BaseModel):
    """One oracle run's outcome (id, terminal status, parsed verdict, wall
    time, and what it cost on a metered backend when a budget was kept)."""

    run_id: UUID
    status: str
    verdict: str | None
    wall_seconds: float
    core_hours: float | None = None
    eur: float | None = None


class CostTotals(BaseModel):
    """A batch's spend against its cap, from the budget ledger."""

    core_hours: float
    eur: float
    cap_eur: float | None
    exhausted: bool = False


class CheckRecord(BaseModel):
    """One artifacts/check snapshot, its specs findings flattened to failure lines."""

    passed: bool
    specs: list[str]
    run_prefixes: list[str] = []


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
    figure_ids: list[str] = Field(default_factory=list)
    custom_figure_ids: list[str] = Field(default_factory=list)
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
    figures: int
    custom_figures: int
    # `::chart{...}` lines in the Project report; None when it is empty.
    report_charts: int | None = None
    must_not_hits: list[str]
    assistant_chars: int
    tokens: TokenTotals


class Outcome(BaseModel):
    """One interview's full recorded outcome."""

    name: str
    batch: str
    kind: Kind
    key: str
    topic: str | None = None
    country: str | None = None
    # Whether the opener quoted a landing tile's seed sentence.
    seeded: bool = False
    assistant_model: str | None
    session_id: UUID | None
    project_id: UUID | None
    report_id: UUID | None = None
    status: Status
    error: str | None
    turns_used: int
    bundle_produced: bool = False
    runs: list[RunRecord] = Field(default_factory=list)
    # Session figures (uploads dropped into chat) and project figure bundles
    # (app-drawn or scripted charts), by id.
    figures: list[str] = Field(default_factory=list)
    custom_figures: list[str] = Field(default_factory=list)
    checks: dict[Stage, CheckRecord | None] = Field(default_factory=dict)
    closure: Closure = "satisfied"
    post_result_turns: int = 0
    wall_seconds: float
    tokens: TokenTotals
    sim_tokens: TokenTotals
    metrics: Metrics | None = None
    # The project report the review was posted as, when it was.
    review_report_id: UUID | None = None


class InterviewRow(BaseModel):
    """One interview's line in the batch summary, enough for an index."""

    name: str
    kind: Kind
    status: Status
    turns_used: int
    wall_seconds: float
    tokens: TokenTotals
    project_id: UUID | None
    session_id: UUID | None
    report_id: UUID | None
    figures: int
    custom_figures: int
    must_not_hits: int
    error: str | None
    # From the review, when one was written.
    goal_met: bool | None = None
    score: float | None = None
    review_report_id: UUID | None = None


class Summary(BaseModel):
    """One batch's roll-up (per-interview status, counts, token totals)."""

    batch: str
    interviews: dict[str, Status]
    counts: dict[Status, int]
    tokens: TokenTotals
    sim_tokens: TokenTotals
    rows: list[InterviewRow] = Field(default_factory=list)
    # Set when the batch kept a core-hour ledger.
    cost: CostTotals | None = None


def _row(outcome: Outcome, review: ReviewScores | None = None) -> InterviewRow:
    metrics = outcome.metrics
    return InterviewRow(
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
        report_id=outcome.report_id,
        figures=len(outcome.figures),
        custom_figures=len(outcome.custom_figures),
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
) -> Summary:
    """Count statuses and sum tokens across a batch's outcomes; `reviews`,
    keyed by interview name, fills each row's review columns."""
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
        rows=[_row(outcome, (reviews or {}).get(outcome.name)) for outcome in outcomes],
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
