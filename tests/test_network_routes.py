"""The network routes end-to-end: route, guard dependency, service, model.

A network always lives in a project and follows its role: VIEWER reads,
EDITOR writes. Anonymous gets 401, a caller with no role on the project gets
404 rather than 403 so ids cannot be probed, and a role that exists but ranks
too low gets 403.
"""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.networks import router as networks_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Network, Project, ProjectRole
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    anonymous,
    authenticate_as,
)


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((networks_router, "/networks"))


def add_network(db: Session, project: Project, name: str = "net") -> Network:
    network = Network(
        user_id=project.user_id,
        project_id=project.id,
        filename=f"{name}.nc",
        record_path=f"/nonexistent/{uuid.uuid4()}",
        name=name,
    )
    db.add(network)
    db.commit()
    db.refresh(network)
    return network


# ---------------------------------------------------------------------------
# Role matrix
# ---------------------------------------------------------------------------


def test_viewer_reads_the_network(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    network = add_network(db, project)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = TestClient(app).get(f"/networks/{network.id}")

    assert res.status_code == 200
    assert res.json()["effective_role"] == "viewer"


def test_viewer_is_403_on_rename(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    network = add_network(db, project)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = TestClient(app).patch(f"/networks/{network.id}", json={"name": "new"})

    assert res.status_code == 403


def test_viewer_is_403_on_delete(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    network = add_network(db, project)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = TestClient(app).delete(f"/networks/{network.id}")

    assert res.status_code == 403


def test_editor_renames_the_network(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    network = add_network(db, project, name="old")
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)

    res = TestClient(app).patch(f"/networks/{network.id}", json={"name": "new"})

    assert res.status_code == 200
    assert res.json()["name"] == "new"
    db.refresh(network)
    assert network.name == "new"


def test_editor_deletes_the_network(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    network = add_network(db, project)
    network_id = network.id
    editor = add_user(db)
    add_member(db, project, editor, ProjectRole.EDITOR)
    authenticate_as(app, editor)

    res = TestClient(app).delete(f"/networks/{network_id}")

    assert res.status_code == 200
    with new_session() as fresh:
        assert fresh.get(Network, network_id) is None


def test_stranger_is_404_on_read_rename_and_delete(app: FastAPI, db: Session) -> None:
    project = add_project(db, add_user(db))
    network = add_network(db, project)
    authenticate_as(app, add_user(db))
    client = TestClient(app)

    assert client.get(f"/networks/{network.id}").status_code == 404
    assert (
        client.patch(f"/networks/{network.id}", json={"name": "x"}).status_code == 404
    )
    assert client.delete(f"/networks/{network.id}").status_code == 404


def test_unknown_network_is_404(app: FastAPI, db: Session) -> None:
    authenticate_as(app, admin_user(db))
    res = TestClient(app).get(f"/networks/{uuid.uuid4()}")

    assert res.status_code == 404


def test_anonymous_gets_401(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    network = add_network(db, project)
    anonymous(app)
    client = TestClient(app)

    assert client.get("/networks/").status_code == 401
    assert client.get(f"/networks/{network.id}").status_code == 401


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------


def test_list_shows_member_and_instance_visible_projects_only(
    app: FastAPI, db: Session
) -> None:
    caller = add_user(db)
    member_project = add_project(db, add_user(db), name="member")
    add_member(db, member_project, caller, ProjectRole.VIEWER)
    add_network(db, member_project, name="mine")
    open_project = add_project(db, add_user(db), instance_visible=True, name="open")
    add_network(db, open_project, name="open-net")
    private_project = add_project(db, add_user(db), name="private")
    add_network(db, private_project, name="hidden")
    authenticate_as(app, caller)

    res = TestClient(app).get("/networks/")

    assert res.status_code == 200
    assert {n["name"] for n in res.json()["data"]} == {"mine", "open-net"}


def test_admin_ordinary_list_is_the_same_as_a_members(
    app: FastAPI, db: Session
) -> None:
    """No admin bypass in the ordinary list: a private project stays hidden
    even from an admin who is not a member of it."""
    add_network(db, add_project(db, add_user(db), name="private"), name="hidden")

    res = TestClient(app).get("/networks/")

    assert res.status_code == 200
    assert res.json()["data"] == []


def test_owners_facet_reflects_what_the_caller_can_see(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    add_network(db, add_project(db, owner), name="mine")
    add_network(db, add_project(db, add_user(db), name="private"), name="hidden")

    res = TestClient(app).get("/networks/")

    assert [o["username"] for o in res.json()["meta"]["owners"]] == [owner.username]


def test_list_filters_by_project(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    inside = add_network(db, project, name="inside")
    add_network(db, add_project(db, owner, name="other"), name="elsewhere")

    res = TestClient(app).get(
        "/networks/",
        params={
            "filter_q": f'{{"type":"in","field":"project","values":["{project.id}"]}}'
        },
    )

    assert [n["name"] for n in res.json()["data"]] == [inside.name]


def test_pending_user_gets_403(app: FastAPI, db: Session) -> None:
    """Authenticated but unauthorized, one rung above the 401."""
    from pypsa_app.backend.models import UserStatus

    authenticate_as(app, add_user(db, status=UserStatus.PENDING))

    res = TestClient(app).get("/networks/")

    assert res.status_code == 403


def test_invalid_filter_q_is_422(app: FastAPI, db: Session) -> None:
    authenticate_as(app, admin_user(db))
    res = TestClient(app).get("/networks/", params={"filter_q": "not json"})

    assert res.status_code == 422
