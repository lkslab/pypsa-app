"""HTTP-seam tests for the admin network endpoints: GET (list everything) and
DELETE (bypasses project membership).

Split out of tests/test_network_routes.py, which now only carries the
ordinary, project-scoped network routes.
"""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.admin.networks import router as admin_networks_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Network, ProjectRole
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((admin_networks_router, "/admin"))


def add_network(db: Session, project, name: str = "net") -> Network:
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


def test_admin_lists_everything_regardless_of_membership(
    app: FastAPI, db: Session
) -> None:
    add_network(db, add_project(db, add_user(db), name="private"), name="theirs")

    res = TestClient(app).get("/admin/networks")

    assert res.status_code == 200
    assert {n["name"] for n in res.json()["data"]} == {"theirs"}


def test_admin_list_by_plain_user_is_403(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/admin/networks")

    assert res.status_code == 403


def test_admin_deletes_a_network_in_a_project_it_is_not_a_member_of(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, add_user(db))
    network = add_network(db, project)
    network_id = network.id

    res = TestClient(app).delete(f"/admin/networks/{network_id}")

    assert res.status_code == 200
    assert "message" in res.json()
    with new_session() as fresh:
        assert fresh.get(Network, network_id) is None


def test_admin_delete_emits_the_audit_event(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    admin = admin_user(db)
    project = add_project(db, add_user(db))
    network = add_network(db, project)

    with caplog.at_level("INFO", logger="pypsa_app.backend.api.deps"):
        res = TestClient(app).delete(f"/admin/networks/{network.id}")

    assert res.status_code == 200
    [record] = [r for r in caplog.records if r.message == "Admin override"]
    assert record.admin_id == str(admin.id)
    assert record.project_id == str(project.id)
    assert record.action == "delete network"


def test_admin_deleting_a_network_in_a_project_it_is_a_member_of_is_not_audited(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    admin = admin_user(db)
    project = add_project(db, add_user(db))
    add_member(db, project, admin, ProjectRole.EDITOR)
    network = add_network(db, project)

    with caplog.at_level("INFO", logger="pypsa_app.backend.api.deps"):
        res = TestClient(app).delete(f"/admin/networks/{network.id}")

    assert res.status_code == 200
    assert not [r for r in caplog.records if r.message == "Admin override"]


def test_admin_holding_only_a_viewer_row_still_deletes_and_is_audited(
    app: FastAPI, db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    """A VIEWER membership row resolves ``via_admin=False``, but PROJECTS_MANAGE_ALL
    is still what makes this delete possible, so it must be audited too."""
    admin = admin_user(db)
    project = add_project(db, add_user(db))
    add_member(db, project, admin, ProjectRole.VIEWER)
    network = add_network(db, project)

    with caplog.at_level("INFO", logger="pypsa_app.backend.api.deps"):
        res = TestClient(app).delete(f"/admin/networks/{network.id}")

    assert res.status_code == 200
    [record] = [r for r in caplog.records if r.message == "Admin override"]
    assert record.admin_id == str(admin.id)
    assert record.project_id == str(project.id)
    assert record.action == "delete network"


def test_admin_delete_of_unknown_network_is_404(app: FastAPI) -> None:
    res = TestClient(app).delete(f"/admin/networks/{uuid.uuid4()}")

    assert res.status_code == 404


def test_admin_delete_by_plain_user_is_403(app: FastAPI, db: Session) -> None:
    network = add_network(db, add_project(db, add_user(db)))
    authenticate_as(app, add_user(db))

    res = TestClient(app).delete(f"/admin/networks/{network.id}")

    assert res.status_code == 403


def test_admin_patch_route_is_gone(app: FastAPI, db: Session) -> None:
    network = add_network(db, add_project(db, add_user(db)))

    res = TestClient(app).patch(f"/admin/networks/{network.id}", json={"name": "x"})

    assert res.status_code in (404, 405)
