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
from pypsa_app.backend.api.routes.networks import router as networks_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Network, User, UserRole, Visibility


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((networks_router, "/networks"))


def add_user(db: Session, role: UserRole = UserRole.USER) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role)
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
        file_path=f"/nonexistent/{uuid.uuid4()}.nc",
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


def test_public_network_is_not_writable_by_a_stranger(app: FastAPI, db: Session) -> None:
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
    authenticate_as(app, add_user(db, UserRole.PENDING))

    res = TestClient(app).get("/networks/")

    assert res.status_code == 403


def test_invalid_filter_q_is_422(app: FastAPI) -> None:
    res = TestClient(app).get("/networks/", params={"filter_q": "not json"})

    assert res.status_code == 422
