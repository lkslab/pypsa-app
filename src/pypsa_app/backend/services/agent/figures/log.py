"""The decision log: every ranker decision as a `FigureDecision` row, fired or
not, with what the user later did about it (lkslab/pypsa-app#495).

The rows are what the gate's constants get fitted on: the candidates with
their features and the provider's answers, the gate's terms, what fired at
which tier, and the outcomes the client reports (`record_outcome`). A fired
entry that got no outcome by the next decision in its session is marked
ignored (`mark_ignored`); the count feeds the gate's fatigue.
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from pypsa_app.backend.models import FigureDecision, utcnow
from pypsa_app.backend.schemas.decision import ChoiceAnswer, NoulAnswer, ScoreAnswer
from pypsa_app.backend.services.agent.figures.choices import PARAM_KEY

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from uuid import UUID

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.decision import DecisionAnswer
    from pypsa_app.backend.services.agent.figures.gate import (
        GateConstants,
        GateOutcome,
        Mode,
        Scored,
    )

__all__ = [
    "RECENT_ROWS",
    "FiredEntry",
    "History",
    "mark_ignored",
    "record_outcome",
    "session_history",
    "write_decision",
]

# How many of a project's newest decisions an outcome is looked up in.
RECENT_ROWS = 200

OutcomeKind = str


@dataclass(frozen=True)
class FiredEntry:
    """One board entry a decision fired, as the log keeps it."""

    entry_id: UUID
    row_id: str
    alias: str
    tier: str
    value: float
    title: str


@dataclass(frozen=True)
class History:
    """What a session's earlier decisions tell the gate about now."""

    turn_index: int
    """Decisions logged in the session so far, one per answered turn."""
    turns_since_figure: int | None
    """Decisions since one last fired, None when none did."""
    ignored: int
    """Fired entries in the session that got no outcome."""
    previous_fired: tuple[str, ...]
    """The titles the latest decision fired, for the `mention` question."""
    previous_entry_ids: tuple[str, ...] = ()
    """The entry ids the latest decision fired, for the `mentioned` outcome."""
    last_window: tuple[str, ...] | None = None
    """The countries the latest decision over a study's input plots framed
    (empty: the default countries), None when none did."""
    last_stage: str | None = None
    """The study stage the latest decision saw, None before any logged one."""


def _answer_dump(answer: DecisionAnswer | None) -> dict[str, Any] | None:
    if isinstance(answer, ScoreAnswer):
        return {"position": answer.position, "probabilities": answer.probabilities}
    if isinstance(answer, ChoiceAnswer):
        return {"choice": answer.choice, "probabilities": answer.probabilities}
    if isinstance(answer, NoulAnswer):
        return {"p_yes": answer.p_yes}
    return None


def _candidate_dump(
    entry: Scored, answers: Mapping[str, DecisionAnswer] | None
) -> dict[str, Any]:
    c = entry.candidate
    return {
        "alias": c.alias,
        "row_id": c.row_id,
        "slug": c.slug,
        **({"query": dict(c.query)} if c.query else {}),
        "scope_kind": c.scope_kind,
        "scope_id": c.scope_id,
        "family": c.family,
        "prior": c.prior,
        "novelty": c.novelty,
        "stage_fit": c.stage_fit,
        "inputs_open": c.inputs_open,
        "cached": c.cached,
        "expected": entry.expected,
        "entropy": entry.entropy,
        "p_none": entry.p_none,
        "value": entry.value,
        "answer": _answer_dump((answers or {}).get(f"s{c.alias[1:]}")),
    }


def write_decision(  # noqa: PLR0913
    db: Session,
    *,
    project_id: UUID,
    session_id: UUID | None,
    message_id: UUID | None,
    mode: Mode,
    provider: str,
    scored: Sequence[Scored],
    answers: Mapping[str, DecisionAnswer] | None,
    outcome: GateOutcome | None,
    constants: GateConstants,
    fired: Sequence[FiredEntry],
    cost: float | None,
    skipped: str | None,
    window: Sequence[str] | None = None,
    stage: str | None = None,
) -> FigureDecision:
    """Log one decision and commit it; `window` is the countries a study's
    input plots framed (empty for the default countries), None outside a
    study; `stage` the study stage it saw."""
    gate: dict[str, Any] = {
        "constants": {
            k: (dict(v) if hasattr(v, "items") else v)
            for k, v in dataclasses.asdict(constants).items()
        },
        "skipped": skipped,
    }
    if window is not None:
        gate["window"] = list(window)
    if stage is not None:
        gate["stage"] = stage
    if outcome is not None:
        gate["terms"] = dict(outcome.terms)
        gate["cost"] = outcome.cost
    dialogue = {
        key: _answer_dump(answer)
        for key, answer in (answers or {}).items()
        if key in ("pick", "act", "asks", "mention")
    }
    if dialogue:
        gate["dialogue"] = dialogue
    # the fields the candidates' plots left to the model, `<alias>_<field>`
    params = {
        key: _answer_dump(answer)
        for key, answer in (answers or {}).items()
        if PARAM_KEY.match(key)
    }
    if params:
        gate["params"] = params
    row = FigureDecision(
        project_id=project_id,
        session_id=session_id,
        message_id=message_id,
        mode=mode,
        provider=provider,
        candidates=[_candidate_dump(s, answers) for s in scored],
        gate=gate,
        fired=[
            {
                "entry_id": str(f.entry_id),
                "row_id": f.row_id,
                "alias": f.alias,
                "tier": f.tier,
                "value": f.value,
                "title": f.title,
            }
            for f in fired
        ],
        cost=cost,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def _session_rows(db: Session, session_id: UUID) -> list[FigureDecision]:
    """The session's decisions, newest first."""
    return list(
        db.scalars(
            select(FigureDecision)
            .where(FigureDecision.session_id == session_id)
            .order_by(FigureDecision.created_at.desc(), FigureDecision.id)
        )
    )


def _fired_ids(row: FigureDecision) -> list[str]:
    return [str(f["entry_id"]) for f in row.fired or [] if isinstance(f, dict)]


def mark_ignored(db: Session, session_id: UUID) -> int:
    """Stamp `ignored` on every fired entry of the session's earlier decisions
    that has no outcome yet, and return how many entries the session has
    ignored in all."""
    now = datetime.now(UTC).isoformat()
    ignored = 0
    for row in _session_rows(db, session_id):
        outcome: dict[str, Any] = dict(row.outcome or {})
        changed = False
        for entry_id in _fired_ids(row):
            seen = dict(outcome.get(entry_id) or {})
            if not seen:
                seen["ignored"] = now
                outcome[entry_id] = seen
                changed = True
            if "ignored" in seen and len(seen) == 1:
                ignored += 1
        if changed:
            row.outcome = outcome
            flag_modified(row, "outcome")
    db.commit()
    return ignored


def session_history(db: Session, session_id: UUID) -> History:
    """What the session's logged decisions say about this moment."""
    rows = _session_rows(db, session_id)
    since: int | None = None
    previous: tuple[str, ...] = ()
    previous_ids: tuple[str, ...] = ()
    for index, row in enumerate(rows):
        if row.fired:
            since = index
            if index == 0:
                previous = tuple(
                    str(f.get("title", "")) for f in row.fired if isinstance(f, dict)
                )
                previous_ids = tuple(_fired_ids(row))
            break
    ignored = sum(
        1
        for row in rows
        for entry_id in _fired_ids(row)
        if set((row.outcome or {}).get(entry_id, {}) or {}) == {"ignored"}
    )
    window = next(
        (
            tuple(str(c) for c in row.gate["window"])
            for row in rows
            if isinstance(row.gate, dict) and isinstance(row.gate.get("window"), list)
        ),
        None,
    )
    stage = next(
        (
            str(row.gate["stage"])
            for row in rows
            if isinstance(row.gate, dict) and row.gate.get("stage")
        ),
        None,
    )
    return History(
        turn_index=len(rows),
        turns_since_figure=since,
        ignored=ignored,
        previous_fired=previous,
        previous_entry_ids=previous_ids,
        last_window=window,
        last_stage=stage,
    )


def record_outcome(
    db: Session, project_id: UUID, entry_id: UUID, kind: OutcomeKind
) -> bool:
    """Note what the user did with a fired entry on the decision that fired
    it; False when no recent decision of the project fired it."""
    key = str(entry_id)
    rows = db.scalars(
        select(FigureDecision)
        .where(FigureDecision.project_id == project_id)
        .order_by(FigureDecision.created_at.desc())
        .limit(RECENT_ROWS)
    )
    for row in rows:
        if key not in _fired_ids(row):
            continue
        outcome: dict[str, Any] = dict(row.outcome or {})
        seen = dict(outcome.get(key) or {})
        seen[kind] = utcnow().isoformat()
        outcome[key] = seen
        row.outcome = outcome
        flag_modified(row, "outcome")
        db.commit()
        return True
    return False
