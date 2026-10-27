"""HTTP-seam tests for project-membership routes: list, add, change role,
remove, and search for a user to add.

The membership guard reuses ``require_project``, so the role ladder itself is
covered by test_project_routes.py; this file covers the membership-specific
refusals (last owner, unknown/duplicate user) and the audit trail each write
leaves.
"""

import logging
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.project_members import router as members_router
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Project, ProjectRole, UserStatus
from pypsa_app.backend.services.access.audit import AUDIT_LOGGER
from pypsa_app.backend.services.access.policy import Access
from pypsa_app.backend.services.projects.members import lookup_users
from pypsa_app.backend.settings import settings
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
    editor_access,
)


def _owner_access() -> Access:
    return editor_access(Project(name="p"), role=ProjectRole.OWNER)


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((projects_router, "/projects"), (members_router, "/projects"))


def test_viewer_lists_members_and_a_stranger_gets_404(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    client = TestClient(app)

    authenticate_as(app, viewer)
    res = client.get(f"/projects/{project.id}/members")
    assert res.status_code == 200
    rows = res.json()["data"]
    assert {(r["user"]["username"], r["role"]) for r in rows} == {
        (owner.username, "owner"),
        (viewer.username, "viewer"),
    }

    authenticate_as(app, add_user(db))
    res = client.get(f"/projects/{project.id}/members")
    assert res.status_code == 404


def test_editor_post_is_403_owner_post_is_201_and_listed(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    newcomer = add_user(db)
    client = TestClient(app)

    authenticate_as(app, editor)
    res = client.post(
        f"/projects/{project.id}/members",
        json={"user_id": str(newcomer.id), "role": "viewer"},
    )
    assert res.status_code == 403

    authenticate_as(app, owner)
    res = client.post(
        f"/projects/{project.id}/members",
        json={"user_id": str(newcomer.id), "role": "editor"},
    )
    assert res.status_code == 201
    assert res.json()["user"]["username"] == newcomer.username
    assert res.json()["role"] == "editor"

    listed = client.get(f"/projects/{project.id}/members")
    assert newcomer.username in [r["user"]["username"] for r in listed.json()["data"]]


def test_admin_without_membership_posts_and_both_events_are_logged(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    project = add_project(db, add_user(db), name="secret")
    admin = admin_user(db)
    newcomer = add_user(db)
    authenticate_as(app, admin)

    with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
        res = TestClient(app).post(
            f"/projects/{project.id}/members",
            json={"user_id": str(newcomer.id), "role": "viewer"},
        )

    assert res.status_code == 201, res.text
    events = {r.message: r for r in caplog.records}
    assert "admin.override" in events
    assert "member.added" in events
    added = events["member.added"]
    assert added.actor_id == str(admin.id)
    assert added.project_id == str(project.id)
    assert added.subject_id == str(newcomer.id)
    assert added.role == "viewer"


def test_adding_an_existing_member_is_409_unknown_user_is_404(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    member = add_user(db)
    add_member(db, project, member, ProjectRole.VIEWER)
    authenticate_as(app, owner)
    client = TestClient(app)

    dup = client.post(
        f"/projects/{project.id}/members",
        json={"user_id": str(member.id), "role": "editor"},
    )
    assert dup.status_code == 409
    assert dup.json()["detail"] == "User is already a member"

    missing = client.post(
        f"/projects/{project.id}/members",
        json={"user_id": str(uuid.uuid4()), "role": "viewer"},
    )
    assert missing.status_code == 404
    assert missing.json()["detail"] == "User not found"


def test_patch_demoting_only_owner_is_409_then_second_owner_allows_it(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    other = add_user(db)
    add_member(db, project, other, ProjectRole.EDITOR)
    authenticate_as(app, owner)
    client = TestClient(app)

    res = client.patch(
        f"/projects/{project.id}/members/{owner.id}", json={"role": "viewer"}
    )
    assert res.status_code == 409
    assert res.json()["detail"] == "A project needs at least one owner"

    promote = client.patch(
        f"/projects/{project.id}/members/{other.id}", json={"role": "owner"}
    )
    assert promote.status_code == 200

    demote = client.patch(
        f"/projects/{project.id}/members/{owner.id}", json={"role": "viewer"}
    )
    assert demote.status_code == 200
    assert demote.json()["role"] == "viewer"


def test_delete_only_owner_is_409_viewer_is_204_and_then_404_on_get(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, owner)
    client = TestClient(app)

    res = client.delete(f"/projects/{project.id}/members/{owner.id}")
    assert res.status_code == 409
    assert res.json()["detail"] == "A project needs at least one owner"

    res = client.delete(f"/projects/{project.id}/members/{viewer.id}")
    assert res.status_code == 204

    authenticate_as(app, viewer)
    res = client.get(f"/projects/{project.id}")
    assert res.status_code == 404


def test_patch_or_delete_on_a_non_member_is_404(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    stranger = add_user(db)
    authenticate_as(app, owner)
    client = TestClient(app)

    patched = client.patch(
        f"/projects/{project.id}/members/{stranger.id}", json={"role": "viewer"}
    )
    assert patched.status_code == 404
    assert patched.json()["detail"] == "Not a member"

    deleted = client.delete(f"/projects/{project.id}/members/{stranger.id}")
    assert deleted.status_code == 404
    assert deleted.json()["detail"] == "Not a member"


def test_adding_a_second_owner_succeeds_on_any_project(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    other = add_user(db)
    authenticate_as(app, owner)
    client = TestClient(app)

    res = client.post(
        f"/projects/{project.id}/members",
        json={"user_id": str(other.id), "role": "owner"},
    )
    assert res.status_code == 201
    assert res.json()["role"] == "owner"


def test_promoting_a_member_to_owner_succeeds_on_any_project(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    other = add_user(db)
    add_member(db, project, other, ProjectRole.EDITOR)
    authenticate_as(app, owner)

    res = TestClient(app).patch(
        f"/projects/{project.id}/members/{other.id}", json={"role": "owner"}
    )
    assert res.status_code == 200
    assert res.json()["role"] == "owner"


def test_lookup_exact_email_and_exact_username_case_insensitive(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    target = add_user(db, email="ExactMatch@example.com")
    authenticate_as(app, owner)
    client = TestClient(app)

    by_email = client.get(
        f"/projects/{project.id}/members/lookup",
        params={"q": "exactmatch@example.com"},
    )
    assert by_email.status_code == 200
    assert [u["username"] for u in by_email.json()["data"]] == [target.username]

    by_username = client.get(
        f"/projects/{project.id}/members/lookup",
        params={"q": target.username.upper()},
    )
    assert by_username.status_code == 200
    assert [u["username"] for u in by_username.json()["data"]] == [target.username]


def test_lookup_route_is_403_for_a_non_owner(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)

    res = TestClient(app).get(
        f"/projects/{project.id}/members/lookup", params={"q": "anything"}
    )
    assert res.status_code == 403


def test_lookup_service_autocomplete_substring_capped_active_only(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "sharing_member_lookup_enabled", True)
    for i in range(12):
        add_user(db, email=f"finder-{i}@example.com")
    disabled = add_user(
        db, email="finder-disabled@example.com", status=UserStatus.DISABLED
    )

    with new_session() as session:
        results = lookup_users(session, _owner_access(), "finder").data

    assert len(results) == 10
    assert disabled.id not in {u.id for u in results}
    usernames = [u.username for u in results]
    assert usernames == sorted(usernames)


def test_lookup_service_autocomplete_off_returns_only_an_exact_match(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "sharing_member_lookup_enabled", False)
    target = add_user(db, email="onlysubstring@example.com")

    with new_session() as session:
        substring = lookup_users(session, _owner_access(), "onlysubstr")
        exact = lookup_users(session, _owner_access(), "onlysubstring@example.com")

    assert substring.data == []
    assert [u.id for u in exact.data] == [target.id]


def test_lookup_route_substring_is_empty_when_disabled_exact_email_still_returns(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    target = add_user(db, email="findme@example.com")
    authenticate_as(app, owner)
    monkeypatch.setattr(settings, "sharing_member_lookup_enabled", False)
    client = TestClient(app)

    substring = client.get(
        f"/projects/{project.id}/members/lookup", params={"q": "findme"}
    )
    assert substring.status_code == 200
    assert substring.json()["data"] == []

    exact = client.get(
        f"/projects/{project.id}/members/lookup",
        params={"q": "findme@example.com"},
    )
    assert exact.status_code == 200
    assert [u["username"] for u in exact.json()["data"]] == [target.username]


def test_each_write_logs_exactly_one_event_with_expected_fields(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    other = add_user(db)
    authenticate_as(app, owner)
    client = TestClient(app)

    with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
        added = client.post(
            f"/projects/{project.id}/members",
            json={"user_id": str(other.id), "role": "viewer"},
        )
        assert added.status_code == 201

        [add_record] = [r for r in caplog.records if r.message == "member.added"]
        assert add_record.actor_id == str(owner.id)
        assert add_record.project_id == str(project.id)
        assert add_record.subject_id == str(other.id)
        assert add_record.role == "viewer"
        caplog.clear()

        changed = client.patch(
            f"/projects/{project.id}/members/{other.id}", json={"role": "editor"}
        )
        assert changed.status_code == 200

        [change_record] = [
            r for r in caplog.records if r.message == "member.role_changed"
        ]
        assert change_record.actor_id == str(owner.id)
        assert change_record.project_id == str(project.id)
        assert change_record.subject_id == str(other.id)
        assert change_record.role == "editor"
        assert change_record.old_role == "viewer"
        caplog.clear()

        removed = client.delete(f"/projects/{project.id}/members/{other.id}")
        assert removed.status_code == 204

        [remove_record] = [r for r in caplog.records if r.message == "member.removed"]
        assert remove_record.actor_id == str(owner.id)
        assert remove_record.project_id == str(project.id)
        assert remove_record.subject_id == str(other.id)
        assert remove_record.role == "editor"
