"""Project routes: listing, visibility, roles and audit."""

import logging
import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    ProjectRole,
)
from pypsa_app.backend.services.access.audit import AUDIT_LOGGER
from tests.helpers.settings import settings_override
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    anonymous,
    authenticate_as,
)


def test_list_hides_other_users_private_projects(app: FastAPI, db: Session) -> None:
    stranger = add_user(db)
    add_project(db, stranger, name="theirs-private")
    add_project(db, stranger, instance_visible=True, name="theirs-public")
    caller = add_user(db)
    add_project(db, caller, name="mine")
    authenticate_as(app, caller)

    res = TestClient(app).get("/projects/")

    assert res.status_code == 200
    assert {p["name"] for p in res.json()["data"]} == {"theirs-public", "mine"}


def test_list_paginates(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    for i in range(3):
        add_project(db, owner, name=f"p{i}")

    res = TestClient(app).get("/projects/", params={"limit": 2, "offset": 1})

    assert res.status_code == 200
    body = res.json()
    assert body["meta"] == {"total": 3, "offset": 1, "limit": 2, "count": 2}


def test_admins_ordinary_list_shows_only_memberships_and_instance_visible(
    app: FastAPI, db: Session
) -> None:
    """The admin bypass widens single-project lookup by id, never the list query."""
    admin = admin_user(db)
    stranger = add_user(db)
    add_project(db, stranger, name="not-mine-and-hidden")
    visible = add_project(db, stranger, instance_visible=True, name="open-to-all")
    mine = add_project(db, admin, name="mine")

    res = TestClient(app).get("/projects/")

    assert res.status_code == 200
    assert {p["name"] for p in res.json()["data"]} == {mine.name, visible.name}


def test_invalid_filter_q_is_422(app: FastAPI) -> None:
    res = TestClient(app).get("/projects/", params={"filter_q": "not json"})

    assert res.status_code == 422


def test_other_users_private_project_is_404_not_403(app: FastAPI, db: Session) -> None:
    project = add_project(db, add_user(db))
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(f"/projects/{project.id}")

    assert res.status_code == 404


def test_public_project_is_readable_but_not_writable_by_a_stranger(
    app: FastAPI, db: Session
) -> None:
    """A viewer role from instance_visible still 403s writes rather than 404ing."""
    project = add_project(db, add_user(db), instance_visible=True)
    authenticate_as(app, add_user(db))
    client = TestClient(app)

    assert client.get(f"/projects/{project.id}").status_code == 200
    assert (
        client.patch(f"/projects/{project.id}", json={"name": "hijacked"}).status_code
        == 403
    )
    assert client.delete(f"/projects/{project.id}").status_code == 403
    db.refresh(project)
    assert project.name == "proj"


def test_a_viewers_patch_is_403(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = TestClient(app).patch(
        f"/projects/{project.id}", json={"instance_visible": True}
    )

    assert res.status_code == 403
    assert res.json()["detail"] == "You need the owner role on this project."


def test_an_editors_rename_is_403_but_an_owner_renames_and_toggles_visibility(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    client = TestClient(app)

    authenticate_as(app, editor)
    assert (
        client.patch(f"/projects/{project.id}", json={"name": "hijacked"}).status_code
        == 403
    )

    authenticate_as(app, owner)
    res = client.patch(
        f"/projects/{project.id}", json={"name": "renamed", "instance_visible": True}
    )
    assert res.status_code == 200
    assert res.json()["name"] == "renamed"
    assert res.json()["instance_visible"] is True


def test_patch_flipping_instance_visible_logs_the_event_resend_logs_nothing(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)
    client = TestClient(app)

    with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
        flipped = client.patch(
            f"/projects/{project.id}", json={"instance_visible": True}
        )
        assert flipped.status_code == 200
        [record] = [
            r for r in caplog.records if r.message == "project.visibility_changed"
        ]
        assert record.actor_id == str(owner.id)
        assert record.project_id == str(project.id)
        assert record.instance_visible == "True"
        caplog.clear()

        resent = client.patch(
            f"/projects/{project.id}", json={"instance_visible": True}
        )
        assert resent.status_code == 200
        assert not [
            r for r in caplog.records if r.message == "project.visibility_changed"
        ]


def test_admin_reading_a_hidden_project_they_do_not_belong_to_is_audited(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    project = add_project(db, add_user(db), name="secret")
    admin = admin_user(db)
    authenticate_as(app, admin)

    with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
        res = TestClient(app).get(f"/projects/{project.id}")

    assert res.status_code == 200
    [record] = [r for r in caplog.records if r.message == "admin.override"]
    assert record.actor_id == str(admin.id)
    assert record.project_id == str(project.id)


def test_admin_reading_an_instance_visible_project_is_not_audited(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    project = add_project(db, add_user(db), instance_visible=True, name="open")
    authenticate_as(app, admin_user(db))

    with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
        res = TestClient(app).get(f"/projects/{project.id}")

    assert res.status_code == 200
    assert not [r for r in caplog.records if r.message == "admin.override"]


def test_admin_reading_an_instance_visible_project_is_audited_when_sharing_is_off(
    app: FastAPI,
    db: Session,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """With the setting off, effective_role grants no implicit viewer, so an
    admin's GET is a genuine override, not a plain read of an open project."""
    project = add_project(db, add_user(db), instance_visible=True, name="open")
    authenticate_as(app, admin_user(db))
    settings_override(mode="server", sharing_instance_visible_enabled=False)

    with caplog.at_level(logging.INFO, logger=AUDIT_LOGGER):
        res = TestClient(app).get(f"/projects/{project.id}")

    assert res.status_code == 200
    [record] = [r for r in caplog.records if r.message == "admin.override"]
    assert record.project_id == str(project.id)


def test_unknown_project_is_404(app: FastAPI) -> None:
    res = TestClient(app).get(f"/projects/{uuid.uuid4()}")

    assert res.status_code == 404


def test_anonymous_gets_401(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    anonymous(app)
    client = TestClient(app)

    res = client.get("/projects/")

    assert res.status_code == 401
    assert res.json() == {"detail": "Authentication required"}
    assert client.get(f"/projects/{project.id}").status_code == 401


# --- sharing_instance_visible_enabled --------------------------------------


def test_instance_visible_project_is_404_to_a_stranger_when_the_setting_is_off(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, add_user(db), instance_visible=True)
    authenticate_as(app, add_user(db))
    client = TestClient(app)

    assert client.get(f"/projects/{project.id}").status_code == 200

    settings_override(mode="server", sharing_instance_visible_enabled=False)

    assert client.get(f"/projects/{project.id}").status_code == 404


def test_list_omits_an_instance_visible_project_when_the_setting_is_off(
    app: FastAPI, db: Session
) -> None:
    stranger = add_user(db)
    add_project(db, stranger, instance_visible=True, name="theirs-public")
    caller = add_user(db)
    add_project(db, caller, name="mine")
    authenticate_as(app, caller)
    settings_override(mode="server", sharing_instance_visible_enabled=False)

    res = TestClient(app).get("/projects/")

    assert res.status_code == 200
    assert {p["name"] for p in res.json()["data"]} == {"mine"}


def test_patch_setting_instance_visible_is_422_when_disabled_description_still_works(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)
    settings_override(mode="server", sharing_instance_visible_enabled=False)
    client = TestClient(app)

    turned_on = client.patch(f"/projects/{project.id}", json={"instance_visible": True})
    assert turned_on.status_code == 422
    assert (
        turned_on.json()["detail"]
        == "Instance-wide visibility is disabled on this instance"
    )

    description_only = client.patch(
        f"/projects/{project.id}", json={"description": "notes"}
    )
    assert description_only.status_code == 200
    assert description_only.json()["description"] == "notes"


def test_response_reports_instance_visible_false_when_disabled_even_if_the_row_is_true(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner, instance_visible=True)
    settings_override(mode="server", sharing_instance_visible_enabled=False)

    res = TestClient(app).get(f"/projects/{project.id}")

    assert res.status_code == 200
    assert res.json()["instance_visible"] is False
    db.refresh(project)
    assert project.instance_visible is True
