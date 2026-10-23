"""The Results board, the figure decision log and the Project report flag:
the constraints the schema holds on its own (lkslab/pypsa-app#495)."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from pypsa_app.backend.models import BoardChart, FigureDecision, Report, User
from tests.helpers.users import add_project

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


@pytest.fixture
def project(engine_db: Session) -> Project:
    system = engine_db.scalar(select(User).where(User.username == "system"))
    owner = system or User(username=f"u-{uuid.uuid4().hex[:8]}")
    if system is None:
        engine_db.add(owner)
        engine_db.commit()
    return add_project(engine_db, owner)


def _chart(project: Project, *, fingerprint: str, position: int = 0) -> BoardChart:
    return BoardChart(
        project_id=project.id,
        scope_kind="network",
        scope_id="networks/one.record",
        position=position,
        definition={"source": "sankey", "form": "sankey", "query": {}},
        fingerprint=fingerprint,
        title="Annual energy flows — one",
        gist="How much energy each carrier supplies over the year.",
        origin="asked",
        version_drawn="1",
    )


def test_a_board_chart_round_trips(engine_db: Session, project: Project) -> None:
    engine_db.add(_chart(project, fingerprint="a" * 64))
    engine_db.commit()
    row = engine_db.scalar(select(BoardChart))
    assert row is not None
    assert row.message_id is None
    assert row.sent_to_report_at is None
    assert row.created_at is not None
    assert row.definition["source"] == "sankey"


def test_the_same_chart_is_never_on_a_board_twice(
    engine_db: Session, project: Project
) -> None:
    engine_db.add(_chart(project, fingerprint="b" * 64))
    engine_db.commit()
    engine_db.add(_chart(project, fingerprint="b" * 64, position=1))
    with pytest.raises(IntegrityError):
        engine_db.commit()
    engine_db.rollback()
    # another network's board may hold the same chart
    other = _chart(project, fingerprint="b" * 64)
    other.scope_id = "networks/two.record"
    engine_db.add(other)
    engine_db.commit()


def test_one_project_report_per_project(engine_db: Session, project: Project) -> None:
    engine_db.add(
        Report(project_id=project.id, name="Project report", project_report=True)
    )
    engine_db.add(Report(project_id=project.id, name="Findings"))
    engine_db.add(Report(project_id=project.id, name="Scratch"))
    engine_db.commit()
    engine_db.add(Report(project_id=project.id, name="Second", project_report=True))
    with pytest.raises(IntegrityError):
        engine_db.commit()
    engine_db.rollback()


def test_a_decision_row_round_trips_without_a_session(
    engine_db: Session, project: Project
) -> None:
    engine_db.add(
        FigureDecision(
            project_id=project.id,
            mode="seed",
            provider="none",
            candidates=[{"row_id": "networks/one.record#02-annual-energy-flows"}],
            gate={"terms": {"base": 0.25}},
            fired=[],
        )
    )
    engine_db.commit()
    row = engine_db.scalar(select(FigureDecision))
    assert row is not None
    assert row.session_id is None
    assert row.outcome is None
    assert row.cost is None
