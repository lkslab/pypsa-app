"""`resolve_access` and `load_project_for_access`: the one project-access ladder."""

import uuid

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.errors import NotFoundError, UnauthenticatedError
from pypsa_app.backend.models import ProjectRole, UserRole, UserStatus
from pypsa_app.backend.services.access.audit import AUDIT_LOGGER
from pypsa_app.backend.services.access.resolve import (
    load_project_for_access,
    resolve_access,
)
from pypsa_app.backend.services.accounts.auth import AccountDisabledError
from pypsa_app.backend.settings import settings
from tests.helpers.users import add_member, add_project, add_user


def _overrides(caplog: pytest.LogCaptureFixture) -> list[object]:
    return [r for r in caplog.records if r.message == "admin.override"]


def test_a_member_resolves_their_role(engine_db: Session) -> None:
    project = add_project(engine_db, add_user(engine_db))
    editor = add_user(engine_db)
    add_member(engine_db, project, editor, ProjectRole.EDITOR)

    access = resolve_access(
        editor, project, not_found="Project not found", action="x", write=True
    )

    assert access.role == ProjectRole.EDITOR
    assert not access.via_admin


def test_a_non_member_is_not_found_without_an_audit_line(
    engine_db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    project = add_project(engine_db, add_user(engine_db))

    with (
        caplog.at_level("INFO", logger=AUDIT_LOGGER),
        pytest.raises(NotFoundError) as refused,
    ):
        resolve_access(
            add_user(engine_db),
            project,
            not_found="Nope",
            action="x",
            write=True,
        )

    assert refused.value.detail == "Nope"
    assert not _overrides(caplog)


def test_a_missing_project_is_not_found(engine_db: Session) -> None:
    with pytest.raises(NotFoundError) as refused:
        resolve_access(
            add_user(engine_db), None, not_found="Gone", action="x", write=False
        )

    assert refused.value.detail == "Gone"


def test_no_user_is_unauthenticated(engine_db: Session) -> None:
    project = add_project(engine_db, add_user(engine_db))

    with pytest.raises(UnauthenticatedError):
        resolve_access(None, project, not_found="n", action="x", write=False)


def test_a_disabled_user_is_refused(engine_db: Session) -> None:
    user = add_user(engine_db, status=UserStatus.DISABLED)
    project = add_project(engine_db, user)

    with pytest.raises(AccountDisabledError):
        resolve_access(user, project, not_found="n", action="x", write=False)


def test_an_admin_read_of_a_closed_project_is_audited_once(
    engine_db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    admin = add_user(engine_db, role=UserRole.ADMIN)
    project = add_project(engine_db, add_user(engine_db))

    with caplog.at_level("INFO", logger=AUDIT_LOGGER):
        access = resolve_access(
            admin, project, not_found="n", action="GET /p", write=False
        )

    assert access.via_admin
    [record] = _overrides(caplog)
    assert record.action == "GET /p"  # type: ignore[attr-defined]
    assert record.actor_id == str(admin.id)  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    ("enabled", "write", "logged"),
    [(True, False, 0), (False, False, 1), (True, True, 1)],
    ids=["read-visible", "read-setting-off", "write-visible"],
)
def test_an_admin_on_an_instance_visible_project(
    engine_db: Session,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    *,
    enabled: bool,
    write: bool,
    logged: int,
) -> None:
    monkeypatch.setattr(settings, "sharing_instance_visible_enabled", enabled)
    admin = add_user(engine_db, role=UserRole.ADMIN)
    project = add_project(engine_db, add_user(engine_db), instance_visible=True)

    with caplog.at_level("INFO", logger=AUDIT_LOGGER):
        resolve_access(admin, project, not_found="n", action="a", write=write)

    assert len(_overrides(caplog)) == logged


def test_a_member_admin_is_not_audited(
    engine_db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    admin = add_user(engine_db, role=UserRole.ADMIN)
    project = add_project(engine_db, admin)

    with caplog.at_level("INFO", logger=AUDIT_LOGGER):
        access = resolve_access(admin, project, not_found="n", action="a", write=True)

    assert not access.via_admin
    assert not _overrides(caplog)


def test_load_project_for_access_loads_members(engine_db: Session) -> None:
    project = add_project(engine_db, add_user(engine_db))
    project_id = project.id
    engine_db.expunge_all()

    loaded = load_project_for_access(engine_db, project_id)

    assert loaded is not None
    assert "members" in loaded.__dict__
    assert load_project_for_access(engine_db, uuid.uuid4()) is None
