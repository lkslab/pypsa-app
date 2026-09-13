"""Report CRUD and the rules that are easy to get wrong.

A report always lives in a project, and read/write access follows the caller's
role on it. VIEWER reads, EDITOR creates, saves, and deletes.
"""

import uuid

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.reports import router as reports_router
from pypsa_app.backend.models import Network, Project, ProjectRole, User
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((reports_router, "/reports"))


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


def caller(db: Session) -> User:
    """The admin the app fixture authenticates as."""
    return admin_user(db)


def add_network(db: Session, project: Project) -> Network:
    network = Network(
        user_id=project.user_id,
        project_id=project.id,
        filename="n.nc",
        record_path=f"/tmp/{uuid.uuid4()}",
    )
    db.add(network)
    db.commit()
    return network


@pytest.fixture
def project(db: Session) -> Project:
    """A project owned by the caller the app fixture authenticates as."""
    return add_project(db, caller(db))


def create(
    client: TestClient, project: Project, network: Network | None = None, **body
) -> dict:
    res = client.post(
        "/reports/",
        json={
            "name": "Overview",
            "project_id": str(project.id),
            "network_ids": [str(network.id)] if network is not None else [],
            **body,
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


def test_creating_without_content_yields_the_default_template(
    client: TestClient, db: Session, project: Project
) -> None:
    network = add_network(db, project)

    report = create(client, project, network)

    content = report["content"]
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
    assert report["project_id"] == str(project.id)
    assert report["effective_role"] == "owner"


def test_creating_without_a_project_is_422(client: TestClient, db: Session) -> None:
    network = add_network(db, add_project(db, caller(db)))

    res = client.post(
        "/reports/", json={"name": "Loose", "network_ids": [str(network.id)]}
    )

    assert res.status_code == 422


def test_creating_in_a_project_the_caller_has_no_role_on_is_404(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    stranger_project = add_project(db, add_user(db))
    authenticate_as(app, add_user(db))

    res = client.post(
        "/reports/", json={"name": "Nope", "project_id": str(stranger_project.id)}
    )

    assert res.status_code == 404


def test_creating_in_a_project_the_caller_can_only_view_is_403(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    res = client.post("/reports/", json={"name": "Nope", "project_id": str(project.id)})

    assert res.status_code == 403


def test_creating_in_an_unknown_project_is_404(client: TestClient) -> None:
    res = client.post(
        "/reports/", json={"name": "Nope", "project_id": str(uuid.uuid4())}
    )

    assert res.status_code == 404


def test_creating_over_a_network_the_caller_cannot_view_is_404(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    private = add_network(db, add_project(db, add_user(db)))
    editor = add_user(db)
    editor_project = add_project(db, editor)
    authenticate_as(app, editor)

    res = client.post(
        "/reports/",
        json={
            "name": "Nope",
            "project_id": str(editor_project.id),
            "network_ids": [str(private.id)],
        },
    )

    assert res.status_code == 404


def test_an_unknown_block_type_is_rejected(
    client: TestClient, db: Session, project: Project
) -> None:
    network = add_network(db, project)

    res = client.post(
        "/reports/",
        json={
            "name": "Bad",
            "project_id": str(project.id),
            "network_ids": [str(network.id)],
            "content": {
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


def test_an_unknown_statistic_is_rejected(
    client: TestClient, db: Session, project: Project
) -> None:
    network = add_network(db, project)

    res = client.post(
        "/reports/",
        json={
            "name": "Bad",
            "project_id": str(project.id),
            "network_ids": [str(network.id)],
            "content": {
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


def test_a_report_can_be_created_with_no_networks(
    client: TestClient, project: Project
) -> None:
    report = create(client, project, name="Bare")

    assert report["network_ids"] == []
    assert report["project_id"] == str(project.id)


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------


def test_the_unscoped_list_shows_every_readable_report(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    open_project = add_project(db, owner, instance_visible=True)
    public = create(client, open_project, add_network(db, open_project))
    private = create(client, add_project(db, owner), add_network(db, open_project))

    authenticate_as(app, add_user(db))
    visible = {r["id"] for r in client.get("/reports/").json()}

    assert public["id"] in visible
    assert private["id"] not in visible


def test_a_report_with_no_networks_is_readable_by_its_owner(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    report = create(client, add_project(db, owner), name="Mine")

    assert client.get(f"/reports/{report['id']}").status_code == 200
    authenticate_as(app, add_user(db))
    assert client.get(f"/reports/{report['id']}").status_code == 404


def test_the_list_is_scoped_to_the_network_asked_about(
    client: TestClient, db: Session, project: Project
) -> None:
    one = add_network(db, project)
    other = add_network(db, project)
    mine = create(client, project, one)
    create(client, project, other)

    res = client.get("/reports/", params={"network_id": str(one.id)})

    assert res.status_code == 200
    assert [r["id"] for r in res.json()] == [mine["id"]]


def test_a_stranger_cannot_read_a_report_in_a_private_project(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    project = add_project(db, owner)
    network = add_network(db, project)
    report = create(client, project, network)

    authenticate_as(app, add_user(db))
    assert client.get(f"/reports/{report['id']}").status_code == 404
    assert client.get("/reports/", params={"network_id": str(network.id)}).json() == []


def test_anyone_can_read_a_report_in_an_instance_visible_project(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    open_project = add_project(db, owner, instance_visible=True)
    network = add_network(db, open_project)
    report = create(client, open_project, network)

    authenticate_as(app, add_user(db))
    assert client.get(f"/reports/{report['id']}").status_code == 200


def test_a_viewer_can_read_but_not_write(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)
    report = create(client, project, name="Viewable")
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)

    authenticate_as(app, viewer)
    assert client.get(f"/reports/{report['id']}").status_code == 200
    res = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "name": "Hijacked"},
    )
    assert res.status_code == 403


def test_an_unknown_report_is_404(client: TestClient) -> None:
    assert client.get(f"/reports/{uuid.uuid4()}").status_code == 404


# ---------------------------------------------------------------------------
# Write
# ---------------------------------------------------------------------------


def test_a_save_carrying_the_current_token_wins(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, add_network(db, project))

    res = client.put(
        f"/reports/{report['id']}",
        json={
            "updated_at": report["updated_at"],
            "name": "Renamed",
            "content": {"sections": []},
        },
    )

    assert res.status_code == 200
    saved = res.json()
    assert saved["name"] == "Renamed"
    assert saved["content"]["sections"] == []
    assert saved["updated_at"] != report["updated_at"]


def test_a_save_on_a_stale_token_is_refused_and_hands_back_the_current_report(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, add_network(db, project))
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
    client: TestClient, db: Session, project: Project
) -> None:
    """Sub-second fidelity is what makes updated_at usable as the token at all."""
    report = create(client, project, add_network(db, project))

    first = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "name": "A"},
    ).json()
    second = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": first["updated_at"], "name": "B"},
    ).json()

    assert first["updated_at"] != report["updated_at"]
    assert second["updated_at"] != first["updated_at"]


def test_a_save_replaces_the_attached_networks_in_the_order_given(
    client: TestClient, db: Session, project: Project
) -> None:
    one, two = add_network(db, project), add_network(db, project)
    report = create(client, project, one)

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
    client: TestClient, db: Session, project: Project
) -> None:
    network = add_network(db, project)
    report = create(client, project, network)

    res = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "name": "Renamed"},
    )

    assert res.json()["network_ids"] == [str(network.id)]


def test_attaching_a_network_the_caller_cannot_view_is_404(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    report = create(client, add_project(db, owner), name="Mine")
    private = add_network(db, add_project(db, add_user(db)))

    res = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "network_ids": [str(private.id)]},
    )

    assert res.status_code == 404


def test_a_stranger_cannot_write_a_report_they_can_read(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    open_project = add_project(db, owner, instance_visible=True)
    network = add_network(db, open_project)
    report = create(client, open_project, network)

    authenticate_as(app, add_user(db))
    res = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "name": "Hijacked"},
    )

    assert res.status_code == 403


def test_a_save_cannot_move_a_report_between_projects(
    client: TestClient, db: Session, project: Project
) -> None:
    """project_id is absent from ReportUpdate, so a save cannot change it."""
    report = create(client, project, add_network(db, project))
    other = add_project(db, caller(db))

    res = client.put(
        f"/reports/{report['id']}",
        json={
            "updated_at": report["updated_at"],
            "name": "Renamed",
            "project_id": str(other.id),
        },
    )

    assert res.status_code == 200, res.text
    assert res.json()["project_id"] == str(project.id)


def test_the_report_list_filters_by_project(
    client: TestClient, db: Session, project: Project
) -> None:
    network = add_network(db, project)
    other = add_project(db, caller(db))
    create(client, project, network, name="Inside")
    create(client, other, add_network(db, other), name="Elsewhere")

    res = client.get(
        "/reports/",
        params={
            "filter_q": f'{{"type":"in","field":"project","values":["{project.id}"]}}'
        },
    )

    assert [r["name"] for r in res.json()] == ["Inside"]


def test_delete_removes_the_report(
    client: TestClient, db: Session, project: Project
) -> None:
    network = add_network(db, project)
    report = create(client, project, network)

    assert client.delete(f"/reports/{report['id']}").status_code == 200
    assert client.get(f"/reports/{report['id']}").status_code == 404
    assert client.get("/reports/", params={"network_id": str(network.id)}).json() == []


def test_a_stranger_cannot_delete_someone_elses_report(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    open_project = add_project(db, owner, instance_visible=True)
    network = add_network(db, open_project)
    report = create(client, open_project, network)

    authenticate_as(app, add_user(db))
    assert client.delete(f"/reports/{report['id']}").status_code == 403
