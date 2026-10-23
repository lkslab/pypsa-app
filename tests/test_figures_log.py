"""The figure decision log: rows, outcomes, ignored entries, session history."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.models import AgentSession, FigureDecision, User
from pypsa_app.backend.services.agent.figures.candidates import Candidate
from pypsa_app.backend.services.agent.figures.gate import (
    DEFAULT_CONSTANTS,
    Fired,
    GateOutcome,
    Scored,
)
from pypsa_app.backend.services.agent.figures.log import (
    FiredEntry,
    mark_ignored,
    record_outcome,
    session_history,
    write_decision,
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


def _scored(alias: str = "f1", value: float = 0.7) -> Scored:
    candidate = Candidate(
        row_id=f"networks/a.record#0{alias[-1]}-plot",
        slug=f"0{alias[-1]}-plot",
        name="Plot",
        network_path="networks/a.record",
        network_name="a",
        role="What it answers.",
        fingerprint="f" * 64,
        alias=alias,
        prior=0.6,
        novelty=1.0,
        stage_fit=1.0,
        inputs_open=0.0,
        cached=False,
    )
    return Scored(candidate, expected=3.0, entropy=0.2, p_none=0.1, value=value)


def _write(
    engine_db: Session,
    project: Project,
    session: AgentSession | None,
    fired: list[FiredEntry],
) -> FigureDecision:
    scored = [_scored()]
    outcome = GateOutcome(
        tuple(Fired(f.row_id, f.alias, f.tier, f.value) for f in fired),
        cost=0.4,
        terms={"base": 0.35, "fatigue": 0.05},
    )
    return write_decision(
        engine_db,
        project_id=project.id,
        session_id=session.id if session else None,
        message_id=None,
        mode="turn" if session else "seed",
        provider="emulation",
        scored=scored,
        answers=None,
        outcome=outcome,
        constants=DEFAULT_CONSTANTS,
        fired=fired,
        cost=0.0001,
        skipped=None,
    )


def test_a_decision_row_keeps_candidates_terms_and_constants(
    engine_db: Session, project: Project
) -> None:
    row = _write(engine_db, project, None, [])
    stored = engine_db.scalar(select(FigureDecision).where(FigureDecision.id == row.id))
    assert stored is not None
    assert stored.mode == "seed"
    assert stored.session_id is None
    assert stored.candidates[0]["alias"] == "f1"
    assert stored.candidates[0]["value"] == 0.7
    assert stored.gate["terms"] == {"base": 0.35, "fatigue": 0.05}
    assert stored.gate["constants"]["tau_ref"] == DEFAULT_CONSTANTS.tau_ref
    assert stored.fired == []
    assert stored.outcome is None


def test_outcomes_land_on_the_decision_that_fired_the_entry(
    engine_db: Session, project: Project, session: AgentSession
) -> None:
    entry = uuid.uuid4()
    fired = [
        FiredEntry(entry, "networks/a.record#01-plot", "f1", "ref", 0.7, "Plot — a")
    ]
    row = _write(engine_db, project, session, fired)

    assert record_outcome(engine_db, project.id, entry, "opened_from_chat")
    assert record_outcome(engine_db, project.id, entry, "sent")
    assert not record_outcome(engine_db, project.id, uuid.uuid4(), "viewed")
    engine_db.refresh(row)
    assert set(row.outcome[str(entry)]) == {"opened_from_chat", "sent"}


def test_history_counts_turns_and_marks_the_ignored(
    engine_db: Session, project: Project, session: AgentSession
) -> None:
    assert session_history(engine_db, session.id).turn_index == 0

    seen, ignored = uuid.uuid4(), uuid.uuid4()
    _write(
        engine_db,
        project,
        session,
        [
            FiredEntry(seen, "networks/a.record#01-plot", "f1", "ref", 0.7, "One — a"),
            FiredEntry(
                ignored, "networks/a.record#02-plot", "f2", "board", 0.5, "Two — a"
            ),
        ],
    )
    record_outcome(engine_db, project.id, seen, "viewed")
    history = session_history(engine_db, session.id)
    assert history.turn_index == 1
    assert history.turns_since_figure == 0
    assert history.previous_fired == ("One — a", "Two — a")
    assert history.ignored == 0

    assert mark_ignored(engine_db, session.id) == 1
    _write(engine_db, project, session, [])
    history = session_history(engine_db, session.id)
    assert history.turn_index == 2
    assert history.turns_since_figure == 1
    assert history.ignored == 1
    assert history.previous_fired == ()

    # a late outcome lifts the ignored mark's weight
    record_outcome(engine_db, project.id, ignored, "viewed")
    assert session_history(engine_db, session.id).ignored == 0
