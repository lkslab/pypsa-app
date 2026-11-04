"""The armed-subject read other service domains use, by subject id."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.models import (
    MonitorKind,
    MonitorState,
    RunStatus,
    utcnow,
)
from pypsa_app.backend.services.agent.monitors import arm_monitor
from pypsa_app.backend.services.monitor_subjects import armed_subject_ids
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
