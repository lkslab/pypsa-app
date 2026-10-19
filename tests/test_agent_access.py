"""`resolve_turn_access`: the turn's project access, from its user alone."""

import uuid

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import ProjectRole, UserRole, UserStatus
from pypsa_app.backend.services.accounts.auth import AccountDisabledError
from pypsa_app.backend.services.agent.access import (
    load_turn_session,
    resolve_turn_access,
    turn_scope,
)
from pypsa_app.backend.settings import settings
from tests.helpers.users import add_member, add_project, add_user


def test_a_member_resolves_their_role(engine_db: Session) -> None:
    owner = add_user(engine_db)
    project = add_project(engine_db, owner)
    editor = add_user(engine_db)
    add_member(engine_db, project, editor, ProjectRole.EDITOR)

    access = resolve_turn_access(engine_db, editor.id, project.id, action="turn")

    assert access.role == ProjectRole.EDITOR
    assert access.user.id == editor.id
    assert access.project.id == project.id
    assert not access.via_admin


def test_a_stranger_is_refused_as_not_found(engine_db: Session) -> None:
    project = add_project(engine_db, add_user(engine_db))

    with pytest.raises(NotFoundError) as exc_info:
        resolve_turn_access(
            engine_db, add_user(engine_db).id, project.id, action="turn"
        )

    assert exc_info.value.status_code == 404
    assert exc_info.value.detail == "Project not found"


def test_a_disabled_member_is_refused_as_disabled(engine_db: Session) -> None:
    owner = add_user(engine_db, status=UserStatus.DISABLED)
    project = add_project(engine_db, owner)

    with pytest.raises(AccountDisabledError):
        resolve_turn_access(engine_db, owner.id, project.id, action="turn")


def test_a_missing_user_or_project_is_refused(engine_db: Session) -> None:
    owner = add_user(engine_db)
    project = add_project(engine_db, owner)

    with pytest.raises(NotFoundError):
        resolve_turn_access(engine_db, uuid.uuid4(), project.id, action="turn")
    with pytest.raises(NotFoundError):
        resolve_turn_access(engine_db, owner.id, uuid.uuid4(), action="turn")


def test_an_instance_visible_project_gives_a_stranger_the_viewer_role(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "sharing_instance_visible_enabled", True)
    project = add_project(engine_db, add_user(engine_db), instance_visible=True)

    access = resolve_turn_access(
        engine_db, add_user(engine_db).id, project.id, action="turn"
    )

    assert access.role == ProjectRole.VIEWER


@pytest.mark.parametrize(
    ("write", "audited"), [(True, True), (False, False)], ids=["write", "read"]
)
def test_an_admin_override_is_audited_on_writes_only(
    engine_db: Session,
    caplog: pytest.LogCaptureFixture,
    *,
    write: bool,
    audited: bool,
) -> None:
    admin = add_user(engine_db, role=UserRole.ADMIN)
    project = add_project(engine_db, add_user(engine_db))

    with caplog.at_level("INFO", logger="pypsa_app.backend.audit"):
        access = resolve_turn_access(
            engine_db, admin.id, project.id, action="turn", write=write
        )

    assert access.via_admin
    records = [r for r in caplog.records if r.message == "admin.override"]
    assert bool(records) is audited
    if audited:
        assert records[0].action == "turn"
        assert records[0].actor_id == str(admin.id)


def test_a_member_admin_is_not_audited(
    engine_db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    admin = add_user(engine_db, role=UserRole.ADMIN)
    project = add_project(engine_db, admin)

    with caplog.at_level("INFO", logger="pypsa_app.backend.audit"):
        access = resolve_turn_access(engine_db, admin.id, project.id, action="turn")

    assert not access.via_admin
    assert not [r for r in caplog.records if r.message == "admin.override"]


def test_turn_scope_resolves_access_on_a_fresh_session(engine_db: Session) -> None:
    owner = add_user(engine_db)
    project = add_project(engine_db, owner)

    with turn_scope(owner.id, project.id, action="turn") as (db, access):
        assert db is not engine_db
        assert access.role == ProjectRole.OWNER


def test_turn_scope_refuses_a_user_disabled_since(engine_db: Session) -> None:
    owner = add_user(engine_db)
    project = add_project(engine_db, owner)
    owner.status = UserStatus.DISABLED
    engine_db.commit()

    with (
        pytest.raises(AccountDisabledError),
        turn_scope(owner.id, project.id, action="turn"),
    ):
        pass


def test_load_turn_session_is_a_404_for_a_deleted_session(engine_db: Session) -> None:
    with pytest.raises(NotFoundError):
        load_turn_session(engine_db, uuid.uuid4())
