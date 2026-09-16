"""Session files: what a session's agents author for a bundle's data changes,
through the back-channel and the service under it."""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.models import (
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserStatus,
)
from pypsa_app.backend.services.agent.session_files import (
    SessionFileError,
    list_session_files,
    read_session_file,
    write_session_file,
)
from pypsa_app.backend.services.project_workdir import (
    create_session_dir,
    session_files_dir,
)
from pypsa_app.backend.settings import API_V1_PREFIX
from pypsa_app.backend.utils.validation import InvalidPathError
from tests.helpers.agent import mint_turn

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (agent_router, AGENT_PREFIX),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
    )


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def _project(db: Session) -> tuple[User, Project]:
    user = User(username=f"sf-{uuid.uuid4().hex[:8]}", status=UserStatus.ACTIVE)
    db.add(user)
    db.commit()
    project = Project(user_id=user.id, name="p", path=None)
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    return user, project


def test_write_read_and_list_through_the_service(app: FastAPI, db: Session) -> None:
    _user, project = _project(db)
    session_id = uuid.uuid4()
    create_session_dir(project, session_id)

    written = write_session_file(project, session_id, "data/minmax.csv", "a,b\n1,2\n")

    assert written == 8
    assert (session_files_dir(project, session_id) / "data" / "minmax.csv").is_file()
    assert read_session_file(project, session_id, "data/minmax.csv") == "a,b\n1,2\n"
    assert [(e.path, e.size) for e in list_session_files(project, session_id)] == [
        ("data/minmax.csv", 8)
    ]


def test_service_refuses_escapes_dot_segments_and_oversize(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _user, project = _project(db)
    session_id = uuid.uuid4()
    create_session_dir(project, session_id)

    for bad in ("../tracker.yaml", "/etc/passwd", ".hidden", "x/../../y"):
        with pytest.raises(InvalidPathError):
            write_session_file(project, session_id, bad, "x")
    with pytest.raises(SessionFileError, match="no session file"):
        read_session_file(project, session_id, "absent.csv")

    from pypsa_app.backend import settings as settings_module

    monkeypatch.setattr(settings_module.settings, "agent_session_file_max_bytes", 4)
    with pytest.raises(SessionFileError, match="over the 4-byte cap"):
        write_session_file(project, session_id, "big.csv", "12345")


def test_routes_write_read_and_list(client: TestClient, db: Session) -> None:
    user, project = _project(db)
    token, _session = mint_turn(db, user, project)
    headers = {"Authorization": f"Bearer {token}"}

    r = client.put(
        f"{AGENT_PREFIX}/files/minmax.csv",
        json={"content": "country,carrier,min\nES,solar,76000\n"},
        headers=headers,
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"path": "minmax.csv", "bytes_written": 35}

    r = client.get(f"{AGENT_PREFIX}/files/minmax.csv", headers=headers)
    assert r.status_code == 200
    assert r.json()["content"].startswith("country,")

    r = client.get(f"{AGENT_PREFIX}/files", headers=headers)
    assert r.status_code == 200
    assert r.json() == {"files": [{"path": "minmax.csv", "size": 35}]}

    r = client.get(f"{AGENT_PREFIX}/files/absent.csv", headers=headers)
    assert r.status_code == 422
    assert r.json()["detail"] == "no session file 'absent.csv'"
