"""Session files: what a session's agents author for a bundle's data changes,
through the turn's workdir actions and the service under them."""

import uuid

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.kernel.workdir import (
    create_session_dir,
    session_files_dir,
)
from pypsa_app.backend.models import (
    Project,
    ProjectMember,
    ProjectRole,
    User,
    UserStatus,
)
from pypsa_app.backend.policy import RoleRequiredError
from pypsa_app.backend.services.agent import workdir_actions
from pypsa_app.backend.services.agent.session_files import (
    SessionFileError,
    list_session_files,
    read_session_file,
    write_session_file,
)
from pypsa_app.backend.utils.validation import InvalidPathError
from tests.helpers.users import editor_access


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))


def _project(db: Session) -> tuple[User, Project]:
    user = User(username=f"sf-{uuid.uuid4().hex[:8]}", status=UserStatus.ACTIVE)
    db.add(user)
    db.commit()
    project = Project(name="p", path=None)
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    return user, project


def test_write_read_and_list_through_the_service(engine_db: Session) -> None:
    _user, project = _project(engine_db)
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
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _user, project = _project(engine_db)
    session_id = uuid.uuid4()
    create_session_dir(project, session_id)

    for bad in ("../specs.yaml", "/etc/passwd", ".hidden", "x/../../y"):
        with pytest.raises(InvalidPathError):
            write_session_file(project, session_id, bad, "x")
    with pytest.raises(SessionFileError, match="no session file"):
        read_session_file(project, session_id, "absent.csv")

    monkeypatch.setattr(settings_module.settings, "agent_session_file_max_bytes", 4)
    with pytest.raises(SessionFileError, match="over the 4-byte cap"):
        write_session_file(project, session_id, "big.csv", "12345")


def test_workdir_actions_write_and_read_a_session_file(engine_db: Session) -> None:
    user, project = _project(engine_db)
    session_id = uuid.uuid4()
    create_session_dir(project, session_id)
    access = editor_access(project, user)

    written = workdir_actions.write_file(
        access, session_id, "minmax.csv", "country,carrier,min\nES,solar,76000\n"
    )
    assert written.model_dump() == {"path": "minmax.csv", "bytes_written": 35}

    read = workdir_actions.read_file(access, session_id, "minmax.csv")
    assert read.content.startswith("country,")

    assert [(e.path, e.size) for e in list_session_files(project, session_id)] == [
        ("minmax.csv", 35)
    ]

    with pytest.raises(SessionFileError) as refused:
        workdir_actions.read_file(access, session_id, "absent.csv")
    assert refused.value.status_code == 422
    assert refused.value.detail == "no session file 'absent.csv'"


def test_workdir_actions_refuse_a_viewers_write(engine_db: Session) -> None:
    user, project = _project(engine_db)
    session_id = uuid.uuid4()
    create_session_dir(project, session_id)

    with pytest.raises(RoleRequiredError):
        workdir_actions.write_file(
            editor_access(project, user, ProjectRole.VIEWER),
            session_id,
            "minmax.csv",
            "x",
        )
