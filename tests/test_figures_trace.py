"""The figure decision trace: what the Figure ranking tab plots."""

from __future__ import annotations

import dataclasses
import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.models import AgentSession, FigureDecision, User
from pypsa_app.backend.services.agent.figures.candidates import Candidate
from pypsa_app.backend.services.agent.figures.gate import (
    DEFAULT_CONSTANTS,
    GateConstants,
    GateContext,
    gate,
    score,
)
from pypsa_app.backend.services.agent.figures.log import FiredEntry, write_decision
from pypsa_app.backend.services.agent.figures.trace import (
    constants_of,
    session_trace,
)
from tests.helpers.users import add_project, add_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


@pytest.fixture
def owner(engine_db: Session) -> User:
    return add_user(engine_db)


@pytest.fixture
def project(engine_db: Session, owner: User) -> Project:
    return add_project(engine_db, owner)


@pytest.fixture
def session(engine_db: Session, owner: User, project: Project) -> AgentSession:
    row = AgentSession(user_id=owner.id, project_id=project.id)
    engine_db.add(row)
    engine_db.commit()
    return row


def _candidate(alias: str, slug: str, prior: float) -> Candidate:
    return Candidate(
        row_id=f"networks/eur-2030.record#{slug}",
        slug=slug,
        name="Plot",
        scope_id="networks/eur-2030.record",
        scope_name="eur-2030",
        role="What it answers.",
        fingerprint=None,
        alias=alias,
        prior=prior,
        novelty=1.0,
        stage_fit=1.0,
        inputs_open=0.0,
        cached=False,
    )


_CANDIDATES = [
    _candidate("f1", "01-energy-flow-graph", 0.9),
    # under the second event slot (k_event 2), so its bar is drawn
    _candidate("f2", "06-cost-treemap", 0.06),
    _candidate("f3", "03-emissions-by-source", 0.05),
]


def _decide(
    db: Session,
    project: Project,
    session: AgentSession,
    constants: GateConstants = DEFAULT_CONSTANTS,
    ctx: GateContext | None = None,
) -> FigureDecision:
    """Score and gate the candidates for real and log the decision, as
    `commit_figures` does."""
    ctx = ctx or GateContext(mode="event", stage="post-oracle")
    scored = score(_CANDIDATES, None, constants)
    outcome = gate(scored, ctx, constants)
    return write_decision(
        db,
        project_id=project.id,
        session_id=session.id,
        message_id=None,
        mode=ctx.mode,
        provider="none",
        scored=scored,
        answers=None,
        outcome=outcome,
        constants=constants,
        fired=[
            FiredEntry(uuid.uuid4(), f.row_id, f.alias, f.tier, f.value, "t")
            for f in outcome.fired
        ],
        cost=None,
        skipped=outcome.skipped,
        stage=ctx.stage,
    )


def test_the_bars_agree_with_the_gate(
    engine_db: Session, project: Project, session: AgentSession
) -> None:
    row = _decide(engine_db, project, session)

    (decision,) = session_trace(engine_db, session.id)

    fired = [c for c in decision.candidates if c.tier is not None]
    unfired = [c for c in decision.candidates if c.tier is None]
    assert fired, "the fixture should fire at least one plot"
    assert unfired, "the fixture should leave at least one plot out"
    for candidate in fired:
        assert candidate.bar is not None
        assert candidate.value > candidate.bar
    first_out = min(unfired, key=lambda c: c.rank)
    assert first_out.bar is not None
    assert first_out.value <= first_out.bar
    assert [c.rank for c in decision.candidates] == [1, 2, 3]
    assert {c.row_id for c in fired} == {f["row_id"] for f in row.fired}
    assert decision.cost == pytest.approx(row.gate["cost"])
    assert decision.ref_bar == pytest.approx(
        row.gate["cost"] + DEFAULT_CONSTANTS.tau_ref
    )


def test_a_decision_reads_with_the_constants_it_was_gated_with(
    engine_db: Session, project: Project, session: AgentSession
) -> None:
    refit = dataclasses.replace(DEFAULT_CONSTANTS, tau_ref=0.9, margin_floor=0.3)
    row = _decide(engine_db, project, session, constants=refit)

    (decision,) = session_trace(engine_db, session.id)

    cost = row.gate["cost"]
    assert decision.ref_bar == pytest.approx(cost + 0.9)
    assert decision.fire_bar == pytest.approx(cost + refit.delta_event + 0.3)


def test_missing_constants_fall_back_to_the_defaults() -> None:
    assert constants_of({"tau_ref": 0.4, "gone": 1}) == dataclasses.replace(
        DEFAULT_CONSTANTS, tau_ref=0.4
    )
    assert constants_of(None) == DEFAULT_CONSTANTS


def test_a_skipped_decision_has_no_bars_and_says_why(
    engine_db: Session, project: Project, session: AgentSession
) -> None:
    write_decision(
        engine_db,
        project_id=project.id,
        session_id=session.id,
        message_id=None,
        mode="turn",
        provider="none",
        scored=[],
        answers=None,
        outcome=None,
        constants=DEFAULT_CONSTANTS,
        fired=[],
        cost=None,
        skipped="no_provider",
    )

    (decision,) = session_trace(engine_db, session.id)

    assert decision.skipped == "no_provider"
    assert decision.candidates == []
    assert decision.fire_bar is None
    assert decision.ref_bar is None
    assert decision.terms == {}


def test_decisions_come_oldest_first_and_labelled(
    engine_db: Session, project: Project, session: AgentSession
) -> None:
    _decide(engine_db, project, session)
    _decide(
        engine_db,
        project,
        session,
        ctx=GateContext(mode="turn", stage="scoping", turn_index=1),
    )

    first, second = session_trace(engine_db, session.id)

    assert (first.index, first.mode) == (1, "event")
    assert (second.index, second.mode) == (2, "turn")
    assert second.fire_bar is not None
    assert first.fire_bar is not None
    assert second.fire_bar > first.fire_bar  # the early scoping turn costs more
    labels = {c.slug: c.label for c in first.candidates}
    assert labels["06-cost-treemap"].endswith("(eur-2030)")
    assert not labels["06-cost-treemap"].startswith("06-")
