"""The network routes end-to-end: route, guard dependency, service, model.

The authorization ladder is asserted through HTTP because that is where it is
wired: anonymous gets 401, pending gets 403, and someone else's private network
is a 404 rather than a 403 so ids cannot be probed.
"""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.admin.networks import (
    router as admin_networks_router,
)
from pypsa_app.backend.api.routes.networks import router as networks_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    Network,
    Project,
    User,
    UserRole,
    UserStatus,
    Visibility,
)


@pytest.fixture
def app(app_factory) -> FastAPI:
    """The network routes, plus the admin ones that write the same rows."""
    return app_factory(
        (networks_router, "/networks"), (admin_networks_router, "/admin")
    )


def add_user(
    db: Session,
    role: UserRole = UserRole.MEMBER,
    status: UserStatus = UserStatus.ACTIVE,
) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role, status=status)
    db.add(user)
    db.commit()
    return user


def add_network(
    db: Session,
    owner: User,
    visibility: Visibility = Visibility.PRIVATE,
    name: str = "net",
) -> Network:
    network = Network(
        user_id=owner.id,
        filename=f"{name}.nc",
        record_path=f"/nonexistent/{uuid.uuid4()}",
        visibility=visibility,
        name=name,
    )
    db.add(network)
    db.commit()
    return network


def authenticate_as(app: FastAPI, user: User) -> None:
    user_id = user.id

    async def _override() -> User:
        with new_session() as session:
            return session.get(User, user_id)

    app.dependency_overrides[get_current_user_optional] = _override


def anonymous(app: FastAPI) -> None:
    async def _none() -> None:
        return None

    app.dependency_overrides[get_current_user_optional] = _none


def admin_user(db: Session) -> User:
    return db.scalar(select(User).where(User.username == "system"))


def test_list_networks_shape(app: FastAPI, db: Session) -> None:
    add_network(db, admin_user(db), name="mine")

    res = TestClient(app).get("/networks/")

    assert res.status_code == 200
    body = res.json()
    assert [n["name"] for n in body["data"]] == ["mine"]
    assert body["meta"]["total"] == 1
    assert body["meta"]["count"] == 1
    assert [o["username"] for o in body["meta"]["owners"]] == ["system"]


def test_list_hides_other_users_private_networks(app: FastAPI, db: Session) -> None:
    stranger = add_user(db)
    add_network(db, stranger, Visibility.PRIVATE, name="theirs-private")
    add_network(db, stranger, Visibility.PUBLIC, name="theirs-public")
    caller = add_user(db)
    add_network(db, caller, Visibility.PRIVATE, name="mine")
    authenticate_as(app, caller)

    res = TestClient(app).get("/networks/")

    assert res.status_code == 200
    names = {n["name"] for n in res.json()["data"]}
    assert names == {"theirs-public", "mine"}


def add_project(db: Session, owner: User, visibility: Visibility) -> Project:
    project = Project(
        user_id=owner.id, name="p", instance_visible=visibility == Visibility.PUBLIC
    )
    db.add(project)
    db.commit()
    return project


def put_in_project(db: Session, network: Network, project: Project) -> None:
    network.project_id = project.id
    db.commit()


def test_a_private_project_hides_a_public_flagged_network_from_the_list(
    app: FastAPI, db: Session
) -> None:
    """The project overrides the row's own flag in SQL, not just in can_access."""
    stranger = add_user(db)
    network = add_network(db, stranger, Visibility.PUBLIC, name="theirs-public")
    put_in_project(db, network, add_project(db, stranger, Visibility.PRIVATE))
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/networks/")

    assert res.status_code == 200
    body = res.json()
    assert body["data"] == []
    assert body["meta"]["owners"] == []


def test_a_public_project_shows_a_private_flagged_network_in_the_list(
    app: FastAPI, db: Session
) -> None:
    stranger = add_user(db)
    network = add_network(db, stranger, Visibility.PRIVATE, name="theirs-private")
    put_in_project(db, network, add_project(db, stranger, Visibility.PUBLIC))
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/networks/")

    assert res.status_code == 200
    assert {n["name"] for n in res.json()["data"]} == {"theirs-private"}


def test_list_reports_the_visibility_the_project_imposes(
    app: FastAPI, db: Session
) -> None:
    """The badge reads effective_visibility, so the list has to carry it."""
    owner = admin_user(db)
    published = add_network(db, owner, Visibility.PRIVATE, name="published")
    put_in_project(db, published, add_project(db, owner, Visibility.PUBLIC))
    hidden = add_network(db, owner, Visibility.PUBLIC, name="hidden")
    put_in_project(db, hidden, add_project(db, owner, Visibility.PRIVATE))
    add_network(db, owner, Visibility.PUBLIC, name="loose")

    res = TestClient(app).get("/networks/")

    assert res.status_code == 200
    reach = {n["name"]: n["effective_visibility"] for n in res.json()["data"]}
    assert reach == {"published": "public", "hidden": "private", "loose": "public"}


def test_visibility_facet_matches_the_reported_visibility(
    app: FastAPI, db: Session
) -> None:
    """A filter that disagreed with the badge would hide the rows it shows."""
    owner = admin_user(db)
    published = add_network(db, owner, Visibility.PRIVATE, name="published")
    put_in_project(db, published, add_project(db, owner, Visibility.PUBLIC))
    hidden = add_network(db, owner, Visibility.PUBLIC, name="hidden")
    put_in_project(db, hidden, add_project(db, owner, Visibility.PRIVATE))
    client = TestClient(app)

    def facet(value: str) -> set[str]:
        res = client.get(
            "/networks/",
            params={
                "filter_q": f'{{"type":"in","field":"visibility","values":["{value}"]}}'
            },
        )
        assert res.status_code == 200, res.text
        return {n["name"] for n in res.json()["data"]}

    assert facet("public") == {"published"}
    assert facet("private") == {"hidden"}


def test_admin_lists_everything(app: FastAPI, db: Session) -> None:
    add_network(db, add_user(db), Visibility.PRIVATE, name="theirs-private")

    res = TestClient(app).get("/networks/")

    assert {n["name"] for n in res.json()["data"]} == {"theirs-private"}


def test_get_own_network(app: FastAPI, db: Session) -> None:
    network = add_network(db, admin_user(db), name="mine")

    res = TestClient(app).get(f"/networks/{network.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["id"] == str(network.id)
    assert body["name"] == "mine"
    assert body["visibility"] == "private"
    assert body["owner"]["username"] == "system"


def test_unknown_network_is_404(app: FastAPI) -> None:
    res = TestClient(app).get(f"/networks/{uuid.uuid4()}")

    assert res.status_code == 404


def test_other_users_private_network_is_404_not_403(app: FastAPI, db: Session) -> None:
    network = add_network(db, add_user(db), Visibility.PRIVATE)
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(f"/networks/{network.id}")

    assert res.status_code == 404


def test_other_users_public_network_is_readable(app: FastAPI, db: Session) -> None:
    network = add_network(db, add_user(db), Visibility.PUBLIC)
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(f"/networks/{network.id}")

    assert res.status_code == 200


def test_owner_updates_name_and_visibility(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    network = add_network(db, owner, name="old")
    authenticate_as(app, owner)

    res = TestClient(app).patch(
        f"/networks/{network.id}",
        json={"name": "new", "visibility": "public"},
    )

    assert res.status_code == 200
    db.refresh(network)
    assert network.name == "new"
    assert network.visibility == Visibility.PUBLIC


def test_owner_attaches_a_network_to_their_project(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    network = add_network(db, owner, Visibility.PUBLIC)
    project = add_project(db, owner, Visibility.PRIVATE)
    authenticate_as(app, owner)

    res = TestClient(app).patch(
        f"/networks/{network.id}", json={"project_id": str(project.id)}
    )

    assert res.status_code == 200
    assert res.json()["project_id"] == str(project.id)
    db.refresh(network)
    assert network.project_id == project.id
    # Attaching leaves the row's own flag alone, the project just overrides it.
    assert network.visibility == Visibility.PUBLIC


def test_owner_detaches_with_an_explicit_null(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    network = add_network(db, owner)
    put_in_project(db, network, add_project(db, owner, Visibility.PRIVATE))
    authenticate_as(app, owner)

    res = TestClient(app).patch(f"/networks/{network.id}", json={"project_id": None})

    assert res.status_code == 200
    assert res.json()["project_id"] is None
    db.refresh(network)
    assert network.project_id is None


def test_move_between_projects_is_one_update(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    network = add_network(db, owner)
    put_in_project(db, network, add_project(db, owner, Visibility.PRIVATE))
    destination = add_project(db, owner, Visibility.PUBLIC)
    authenticate_as(app, owner)

    res = TestClient(app).patch(
        f"/networks/{network.id}", json={"project_id": str(destination.id)}
    )

    assert res.status_code == 200
    db.refresh(network)
    assert network.project_id == destination.id


def test_attaching_to_someone_elses_project_is_404(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    network = add_network(db, owner)
    stranger_project = add_project(db, add_user(db), Visibility.PUBLIC)
    authenticate_as(app, owner)

    res = TestClient(app).patch(
        f"/networks/{network.id}", json={"project_id": str(stranger_project.id)}
    )

    assert res.status_code == 404
    db.refresh(network)
    assert network.project_id is None


def test_an_admin_cannot_detach_someone_elses_network(
    app: FastAPI, db: Session
) -> None:
    """Detaching can flip effective visibility, so it stays the owner's call.

    The app fixture authenticates as the admin, who may otherwise modify the row.
    """
    stranger = add_user(db)
    network = add_network(db, stranger)
    project = add_project(db, stranger, Visibility.PRIVATE)
    put_in_project(db, network, project)

    res = TestClient(app).patch(f"/networks/{network.id}", json={"project_id": None})

    assert res.status_code == 404
    db.refresh(network)
    assert network.project_id == project.id


def test_admin_owner_transfer_detaches_from_the_project(
    app: FastAPI, db: Session
) -> None:
    """A project and its contents share one owner, so a handover breaks the tie."""
    owner = add_user(db)
    network = add_network(db, owner)
    put_in_project(db, network, add_project(db, owner, Visibility.PRIVATE))
    new_owner = add_user(db)

    res = TestClient(app).patch(
        f"/admin/networks/{network.id}", json={"user_id": str(new_owner.id)}
    )

    assert res.status_code == 200, res.text
    db.refresh(network)
    assert network.user_id == new_owner.id
    assert network.project_id is None


def test_admin_deletes_another_users_network(app: FastAPI, db: Session) -> None:
    network = add_network(db, add_user(db))
    network_id = network.id

    res = TestClient(app).delete(f"/admin/networks/{network_id}")

    assert res.status_code == 200
    assert "message" in res.json()
    with new_session() as fresh:
        assert fresh.get(Network, network_id) is None


def test_admin_delete_of_unknown_network_is_404(app: FastAPI, db: Session) -> None:
    res = TestClient(app).delete(f"/admin/networks/{uuid.uuid4()}")

    assert res.status_code == 404


def test_admin_delete_by_plain_user_is_403(app: FastAPI, db: Session) -> None:
    network = add_network(db, add_user(db))
    authenticate_as(app, add_user(db))

    res = TestClient(app).delete(f"/admin/networks/{network.id}")

    assert res.status_code == 403


def test_patch_without_project_id_leaves_the_attachment(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    network = add_network(db, owner)
    project = add_project(db, owner, Visibility.PRIVATE)
    put_in_project(db, network, project)
    authenticate_as(app, owner)

    res = TestClient(app).patch(f"/networks/{network.id}", json={"name": "renamed"})

    assert res.status_code == 200
    db.refresh(network)
    assert network.project_id == project.id


def test_list_filters_by_project_and_by_unassigned(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    project = add_project(db, owner, Visibility.PRIVATE)
    inside = add_network(db, owner, name="inside")
    put_in_project(db, inside, project)
    add_network(db, owner, name="loose")
    client = TestClient(app)

    in_project = client.get(
        "/networks/",
        params={
            "filter_q": f'{{"type":"in","field":"project","values":["{project.id}"]}}'
        },
    )
    unassigned = client.get(
        "/networks/",
        params={"filter_q": '{"type":"in","field":"project","values":["none"]}'},
    )

    assert [n["name"] for n in in_project.json()["data"]] == ["inside"]
    assert [n["name"] for n in unassigned.json()["data"]] == ["loose"]


def test_public_network_is_not_writable_by_a_stranger(
    app: FastAPI, db: Session
) -> None:
    """Modify access hides as 404, same as read on a private one."""
    network = add_network(db, add_user(db), Visibility.PUBLIC)
    authenticate_as(app, add_user(db))

    res = TestClient(app).patch(f"/networks/{network.id}", json={"name": "hijacked"})

    assert res.status_code == 404
    db.refresh(network)
    assert network.name == "net"


def test_owner_deletes_their_network(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    network = add_network(db, owner)
    network_id = network.id
    authenticate_as(app, owner)

    res = TestClient(app).delete(f"/networks/{network_id}")

    assert res.status_code == 200
    assert "message" in res.json()
    with new_session() as fresh:
        assert fresh.get(Network, network_id) is None


def test_anonymous_gets_401(app: FastAPI, db: Session) -> None:
    network = add_network(db, admin_user(db))
    anonymous(app)
    client = TestClient(app)

    assert client.get("/networks/").status_code == 401
    assert client.get(f"/networks/{network.id}").status_code == 401


def test_pending_user_gets_403(app: FastAPI, db: Session) -> None:
    """Authenticated but unauthorized, one rung above the 401."""
    authenticate_as(app, add_user(db, status=UserStatus.PENDING))

    res = TestClient(app).get("/networks/")

    assert res.status_code == 403


def test_invalid_filter_q_is_422(app: FastAPI) -> None:
    res = TestClient(app).get("/networks/", params={"filter_q": "not json"})

    assert res.status_code == 422
