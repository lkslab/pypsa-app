"""Fixtures for the loop tests."""

import pytest

from pypsa_app.backend.models import (
    AgentSession,
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserRole,
    UserStatus,
)
from tests.backend.agent.loop.helpers import PROJECT_ID, SESSION_ID, USER_ID


@pytest.fixture(autouse=True)
def _rows(engine_db) -> None:
    """The user, project and session every request in these tests carries, so a tool's
    service call resolves the turn's access on a real row."""
    engine_db.add(
        User(
            id=USER_ID,
            username="loop-user",
            role=UserRole.MEMBER,
            status=UserStatus.ACTIVE,
        )
    )
    project = Project(id=PROJECT_ID, name="p")
    project.members.append(ProjectMember(user_id=USER_ID, role=ProjectRole.OWNER))
    engine_db.add(project)
    engine_db.add(AgentSession(id=SESSION_ID, user_id=USER_ID, project_id=PROJECT_ID))
    engine_db.commit()
