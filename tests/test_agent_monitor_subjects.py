"""The narrow monitor surface other service domains use, by subject id."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.models import (
    AgentMonitor,
    MonitorKind,
    MonitorState,
    RunStatus,
    utcnow,
)
from pypsa_app.backend.services.agent.monitor_subjects import (
    armed_subject_ids,
    clear_monitor,
    clear_subject_monitors,
)
from pypsa_app.backend.services.agent.monitors import arm_monitor
from tests.helpers.agent_monitors import add_run, add_session
from tests.helpers.users import add_project, add_user

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory()


def test_armed_subject_ids_returns_only_the_users_own_armed_subjects(
    db: Session,
) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    other_user = add_user(db)
    other_project = add_project(db, other_user)
    other_session = add_session(db, other_user, other_project)

    armed_run = add_run(db, project=project, status=RunStatus.RUNNING)
    arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=armed_run.id,
        name="a.yaml",
        message="watching",
    )
    fired_run = add_run(db, project=project, status=RunStatus.COMPLETED)
    fired = arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=fired_run.id,
        name="b.yaml",
        message="watching",
    )
    other_run = add_run(db, project=other_project, status=RunStatus.RUNNING)
    arm_monitor(
        db,
        session=other_session,
        kind=MonitorKind.RUN,
        subject_id=other_run.id,
        name="c.yaml",
        message="watching",
    )

    fired.state = MonitorState.FIRED
    fired.outcome = {"status": "COMPLETED", "exit_code": 0, "status_reason": None}
    fired.settled_at = utcnow()
    db.commit()

    result = armed_subject_ids(
        db,
        user=user,
        subject_ids=[armed_run.id, fired_run.id, other_run.id],
    )

    assert result == {armed_run.id}


def test_armed_subject_ids_empty_input_returns_empty_set_without_querying(
    db: Session,
) -> None:
    user = add_user(db)

    assert armed_subject_ids(db, user=user, subject_ids=[]) == set()


def test_clear_subject_monitors_settles_armed_rows_across_sessions(db: Session) -> None:
    user = add_user(db)
    project = add_project(db, user)
    session_a = add_session(db, user, project)
    session_b = add_session(db, user, project)
    session_c = add_session(db, user, project)
    subject_id = uuid.uuid4()

    armed_a = arm_monitor(
        db,
        session=session_a,
        kind=MonitorKind.TASK,
        subject_id=subject_id,
        name="task",
        message="watching a",
    )
    armed_b = arm_monitor(
        db,
        session=session_b,
        kind=MonitorKind.TASK,
        subject_id=subject_id,
        name="task",
        message="watching b",
    )
    other_run = add_run(db, project=project, status=RunStatus.RUNNING)
    unrelated = arm_monitor(
        db,
        session=session_a,
        kind=MonitorKind.RUN,
        subject_id=other_run.id,
        name="a.yaml",
        message="watching unrelated",
    )
    already_settled = AgentMonitor(
        session_id=session_c.id,
        subject_id=subject_id,
        kind=MonitorKind.TASK,
        name="task",
        message="watching",
        state=MonitorState.CLEARED,
        outcome={"state": "REVOKED"},
        settled_at=utcnow(),
    )
    db.add(already_settled)
    db.commit()
    original_settled_at = already_settled.settled_at

    count = clear_subject_monitors(db, subject_id)
    db.commit()

    assert count == 2
    for monitor in (armed_a, armed_b):
        db.refresh(monitor)
        assert monitor.state == MonitorState.CLEARED
        assert monitor.outcome == {"state": "REVOKED"}
        assert monitor.settled_at is not None

    db.refresh(unrelated)
    assert unrelated.state == MonitorState.ARMED

    db.refresh(already_settled)
    assert already_settled.settled_at == original_settled_at


def test_clear_subject_monitors_no_armed_rows_returns_zero(db: Session) -> None:
    count = clear_subject_monitors(db, uuid.uuid4())

    assert count == 0


def test_clear_monitor_settles_to_cleared_with_json_safe_outcome() -> None:
    monitor = AgentMonitor()
    now = utcnow()

    clear_monitor(monitor, {"id": uuid.uuid4()}, now)

    assert monitor.state == MonitorState.CLEARED
    assert isinstance(monitor.outcome["id"], str)
    assert monitor.settled_at == now
