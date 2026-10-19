"""`clone_session_workflow` over the real task queue: the clone lands as a
`clone` task of the turn's user and project, with the session's monitor on it."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import AgentMonitor, MonitorKind, Task
from pypsa_app.backend.services.agent import turn_actions
from tests.helpers.agent_monitors import add_session
from tests.helpers.users import add_project, add_user, editor_access

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))


async def test_clone_arms_a_monitor_on_the_queued_clone_task(
    engine_db: Session,
) -> None:
    user = add_user(engine_db)
    project = add_project(engine_db, user)
    session = add_session(engine_db, user, project)

    cloned = await turn_actions.clone_session_workflow(
        engine_db,
        editor_access(project, user),
        session,
        workflow="https://example.com/study.git",
        ref=None,
    )
    engine_db.commit()

    with new_session() as fresh:
        task = fresh.get(Task, uuid.UUID(cloned.task_id))
        assert task is not None
        assert task.kind == "clone"
        assert task.project_id == project.id
        assert task.user_id == user.id
        monitor = fresh.get(AgentMonitor, cloned.monitor_id)
        assert monitor is not None
        assert monitor.subject_id == task.id
        assert monitor.session_id == session.id
        assert monitor.kind == MonitorKind.TASK
