"""Report CRUD, and the two rules that are easy to get wrong:

read access follows the networks a report is about, and a save based on a
version someone else replaced is refused rather than silently winning.
"""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import get_current_user_optional
from pypsa_app.backend.api.routes.reports import router as reports_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Network, User, UserRole, Visibility


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((reports_router, "/reports"))


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def caller(db: Session) -> User:
    """The admin the app fixture authenticates as."""
    return db.scalar(select(User).where(User.username == "system"))


def add_user(db: Session, role: UserRole = UserRole.USER) -> User:
    user = User(username=f"u-{uuid.uuid4().hex[:8]}", role=role)
    db.add(user)
    db.commit()
    return user


def add_network(
    db: Session, owner: User, visibility: Visibility = Visibility.PRIVATE
) -> Network:
    network = Network(
        user_id=owner.id,
        filename="n.nc",
        file_path=f"/tmp/{uuid.uuid4()}.nc",
        visibility=visibility,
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


def create(client: TestClient, network: Network, **body) -> dict:
    res = client.post(
        "/reports/",
        json={"name": "Overview", "network_ids": [str(network.id)], **body},
    )
    assert res.status_code == 201, res.text
    return res.json()


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


def test_creating_without_content_yields_the_default_template(
    client: TestClient, db: Session
) -> None:
    network = add_network(db, caller(db))

    report = create(client, network)

    content = report["content"]
    assert content["version"] == 2
    assert [s["title"] for s in content["sections"]] == [
        "Headlines",
        "Capacity",
        "Dispatch",
        "Costs",
    ]
    assert [b["statistic"] for b in content["sections"][0]["blocks"]] == [
        "optimal_capacity",
        "system_cost",
        "curtailment",
    ]
    assert report["network_ids"] == [str(network.id)]


def test_creating_over_a_network_the_caller_cannot_read_is_404(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    private = add_network(db, add_user(db))
    authenticate_as(app, add_user(db))

    res = client.post(
        "/reports/", json={"name": "Nope", "network_ids": [str(private.id)]}
    )

    assert res.status_code == 404


def test_an_unknown_block_type_is_rejected(client: TestClient, db: Session) -> None:
    network = add_network(db, caller(db))

    res = client.post(
        "/reports/",
        json={
            "name": "Bad",
            "network_ids": [str(network.id)],
            "content": {
                "version": 1,
                "kpis": [],
                "sections": [
                    {
                        "id": "s1",
                        "title": "S",
                        "blocks": [{"type": "iframe", "id": "b1", "src": "evil"}],
                    }
                ],
            },
        },
    )

    assert res.status_code == 422


def test_an_unknown_statistic_is_rejected(client: TestClient, db: Session) -> None:
    network = add_network(db, caller(db))

    res = client.post(
        "/reports/",
        json={
            "name": "Bad",
            "network_ids": [str(network.id)],
            "content": {
                "version": 1,
                "kpis": [],
                "sections": [
                    {
                        "id": "s1",
                        "title": "S",
                        "blocks": [
                            {
                                "type": "chart",
                                "id": "b1",
                                "statistic": "os.system",
                                "viz": "bar",
                            }
                        ],
                    }
                ],
            },
        },
    )

    assert res.status_code == 422


def test_a_report_can_be_created_with_no_networks(client: TestClient) -> None:
    res = client.post("/reports/", json={"name": "Detached"})

    assert res.status_code == 201, res.text
    assert res.json()["network_ids"] == []


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------


def test_the_unscoped_list_shows_every_readable_report(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    public = create(client, add_network(db, owner, Visibility.PUBLIC))
    private = create(client, add_network(db, owner, Visibility.PRIVATE))
    detached = client.post("/reports/", json={"name": "Mine"}).json()

    authenticate_as(app, add_user(db))
    visible = {r["id"] for r in client.get("/reports/").json()}

    assert public["id"] in visible
    assert private["id"] not in visible
    assert detached["id"] not in visible


def test_a_detached_report_is_readable_by_its_owner(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    report = client.post("/reports/", json={"name": "Mine"}).json()

    assert client.get(f"/reports/{report['id']}").status_code == 200
    authenticate_as(app, add_user(db))
    assert client.get(f"/reports/{report['id']}").status_code == 404


def test_the_list_is_scoped_to_the_network_asked_about(
    client: TestClient, db: Session
) -> None:
    owner = caller(db)
    one = add_network(db, owner)
    other = add_network(db, owner)
    mine = create(client, one)
    create(client, other)

    res = client.get("/reports/", params={"network_id": str(one.id)})

    assert res.status_code == 200
    assert [r["id"] for r in res.json()] == [mine["id"]]


def test_a_stranger_cannot_read_a_report_about_a_private_network(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    network = add_network(db, owner, Visibility.PRIVATE)
    authenticate_as(app, owner)
    report = create(client, network)

    authenticate_as(app, add_user(db))
    assert client.get(f"/reports/{report['id']}").status_code == 404
    assert client.get("/reports/", params={"network_id": str(network.id)}).json() == []


def test_anyone_can_read_a_report_about_a_public_network(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    network = add_network(db, owner, Visibility.PUBLIC)
    authenticate_as(app, owner)
    report = create(client, network)

    authenticate_as(app, add_user(db))
    assert client.get(f"/reports/{report['id']}").status_code == 200


def test_an_unknown_report_is_404(client: TestClient) -> None:
    assert client.get(f"/reports/{uuid.uuid4()}").status_code == 404


# ---------------------------------------------------------------------------
# Write
# ---------------------------------------------------------------------------


def test_a_save_carrying_the_current_token_wins(
    client: TestClient, db: Session
) -> None:
    report = create(client, add_network(db, caller(db)))

    res = client.put(
        f"/reports/{report['id']}",
        json={
            "updated_at": report["updated_at"],
            "name": "Renamed",
            "content": {"version": 1, "kpis": [], "sections": []},
        },
    )

    assert res.status_code == 200
    saved = res.json()
    assert saved["name"] == "Renamed"
    assert saved["content"]["sections"] == []
    assert saved["updated_at"] != report["updated_at"]


def test_a_save_on_a_stale_token_is_refused_and_hands_back_the_current_report(
    client: TestClient, db: Session
) -> None:
    report = create(client, add_network(db, caller(db)))
    stale = report["updated_at"]

    first = client.put(
        f"/reports/{report['id']}", json={"updated_at": stale, "name": "First"}
    )
    assert first.status_code == 200

    second = client.put(
        f"/reports/{report['id']}", json={"updated_at": stale, "name": "Second"}
    )

    assert second.status_code == 409
    current = second.json()["detail"]["report"]
    assert current["name"] == "First"
    assert current["updated_at"] == first.json()["updated_at"]


def test_two_saves_in_the_same_second_get_distinct_tokens(
    client: TestClient, db: Session
) -> None:
    """Sub-second fidelity is what makes updated_at usable as the token at all."""
    report = create(client, add_network(db, caller(db)))

    first = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "name": "A"},
    ).json()
    second = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": first["updated_at"], "name": "B"},
    ).json()

    assert first["updated_at"] != second["updated_at"]
    assert second["updated_at"] != report["updated_at"]


def test_a_save_replaces_the_attached_networks_in_the_order_given(
    client: TestClient, db: Session
) -> None:
    owner = caller(db)
    one, two = add_network(db, owner), add_network(db, owner)
    report = create(client, one)

    attached = client.put(
        f"/reports/{report['id']}",
        json={
            "updated_at": report["updated_at"],
            "network_ids": [str(two.id), str(one.id)],
        },
    )
    assert attached.status_code == 200, attached.text
    assert attached.json()["network_ids"] == [str(two.id), str(one.id)]

    detached = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": attached.json()["updated_at"], "network_ids": []},
    )
    assert detached.status_code == 200
    assert detached.json()["network_ids"] == []


def test_a_save_omitting_network_ids_leaves_the_attachments_alone(
    client: TestClient, db: Session
) -> None:
    network = add_network(db, caller(db))
    report = create(client, network)

    res = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "name": "Renamed"},
    )

    assert res.json()["network_ids"] == [str(network.id)]


def test_attaching_a_network_the_caller_cannot_read_is_404(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    report = client.post("/reports/", json={"name": "Mine"}).json()
    private = add_network(db, add_user(db))

    res = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "network_ids": [str(private.id)]},
    )

    assert res.status_code == 404


def test_a_stranger_cannot_write_a_report_about_a_network_they_can_read(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    network = add_network(db, owner, Visibility.PUBLIC)
    authenticate_as(app, owner)
    report = create(client, network)

    authenticate_as(app, add_user(db))
    res = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "name": "Hijacked"},
    )

    assert res.status_code == 404


def test_delete_removes_the_report(client: TestClient, db: Session) -> None:
    network = add_network(db, caller(db))
    report = create(client, network)

    assert client.delete(f"/reports/{report['id']}").status_code == 200
    assert client.get(f"/reports/{report['id']}").status_code == 404
    assert client.get("/reports/", params={"network_id": str(network.id)}).json() == []


def test_a_stranger_cannot_delete_someone_elses_report(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    network = add_network(db, owner, Visibility.PUBLIC)
    authenticate_as(app, owner)
    report = create(client, network)

    authenticate_as(app, add_user(db))
    assert client.delete(f"/reports/{report['id']}").status_code == 404
