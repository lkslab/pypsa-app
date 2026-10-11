"""The project routes end-to-end, covering route, guard, service and cascade.

Projects are the container the rest of the app hangs off, so the guard ladder is
asserted through HTTP like the other resources. Anonymous gets 401, pending gets
403, and someone else's private project 404 rather than 403.
"""

import asyncio
import json
import logging
import threading
import uuid
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from httpx import Response
from sqlalchemy import text
from sqlalchemy.orm import Session, object_session

import pypsa_app.backend.api.routes.projects as projects_module
from agent_contract.errors import ErrorCode
from pypsa_app.backend.api.routes.projects import local_router as projects_local_router
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.database import new_session
from pypsa_app.backend.kernel.workdir import (
    project_dir,
    project_figure_dir,
    report_file_path,
    write_report_file,
)
from pypsa_app.backend.models import (
    AgentSession,
    Chart,
    Network,
    Project,
    ProjectRole,
    Report,
    Run,
    RunStatus,
    User,
    UserStatus,
    utcnow,
)
from pypsa_app.backend.process.command import GitError
from pypsa_app.backend.schemas.task import TaskQueuedResponse
from pypsa_app.backend.services.figures.bundles import FigureMeta, create_bundle
from pypsa_app.backend.services.projects import git as workdir_git
from pypsa_app.backend.services.projects import project as project_service
from pypsa_app.backend.services.projects.project import apply_generated_project_name
from pypsa_app.backend.services.projects.workflow import (
    WORKFLOW_CLONE_TAG,
    clone_workflow,
    default_workflow_url,
    project_tag,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.tasks import flows as flows_module
from pypsa_app.backend.workflows.profile import PROFILES
from tests.helpers.git import git, mark_checkout
from tests.helpers.networks import add_network as _add_network_row
from tests.helpers.networks import clashing_network_file
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    anonymous,
    authenticate_as,
    bearer_identity,
    credential_headers,
)
from tests.helpers.waiting import wait_for


@pytest.fixture
def app(app_factory) -> FastAPI:
    # Local router first, matching main._include_routers, so /browse isn't
    # swallowed by GET /{project_id}.
    return app_factory(
        (projects_local_router, "/projects"), (projects_router, "/projects")
    )


def add_network(db: Session, project: Project, name: str = "net") -> Network:
    """Like the shared factory, but with a real on-disk record (under
    networks_path, which delete treats as owned) since this file's cascade
    tests check that the file, not just the row, is cleaned up."""
    path = settings.networks_path / str(uuid.uuid4())
    path.mkdir(parents=True, exist_ok=True)
    (path / "record.parquet").write_bytes(b"parquet-ish")
    return _add_network_row(db, project, name=name, record_path=str(path))


def add_run(db: Session, project: Project, workflow: str = "wf") -> Run:
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow=workflow,
    )
    db.add(run)
    db.commit()
    return run


def add_report(db: Session, project: Project, name: str = "rep") -> Report:
    report = Report(
        project_id=project.id,
        name=name,
    )
    db.add(report)
    db.commit()
    return report


def add_session(
    db: Session, owner: User, project: Project, name: str = "sess"
) -> AgentSession:
    session = AgentSession(
        user_id=owner.id,
        project_id=project.id,
        name=name,
    )
    db.add(session)
    db.commit()
    return session


def test_create_read_update_delete_a_project(app: FastAPI, db: Session) -> None:
    client = TestClient(app)

    created = client.post("/projects/", json={"name": "grid", "description": "d"})
    assert created.status_code == 201
    body = created.json()
    assert body["name"] == "grid"
    assert body["description"] == "d"
    assert body["instance_visible"] is False
    assert body["effective_role"] == "owner"
    assert body["via_admin"] is False
    assert body["name_is_default"] is False
    project_id = body["id"]

    fetched = client.get(f"/projects/{project_id}")
    assert fetched.status_code == 200
    assert fetched.json()["name"] == "grid"

    patched = client.patch(
        f"/projects/{project_id}", json={"name": "grid2", "instance_visible": True}
    )
    assert patched.status_code == 200
    assert patched.json()["name"] == "grid2"
    assert patched.json()["instance_visible"] is True

    deleted = client.delete(f"/projects/{project_id}")
    assert deleted.status_code == 200
    assert client.get(f"/projects/{project_id}").status_code == 404


def test_create_leaves_an_app_dir_with_no_workflow_clone(
    app: FastAPI, db: Session
) -> None:
    """A provisioned project's `.pypsa-app/` container exists the moment the row
    does, with no clone needed, so the assistant's artifacts work before any
    workflow is cloned.
    """
    client = TestClient(app)

    created = client.post("/projects/", json={"name": "grid"})
    assert created.status_code == 201
    project_id = created.json()["id"]

    workdir = project_dir(db.get(Project, uuid.UUID(project_id)))
    app_dir = workdir / ".pypsa-app"
    assert app_dir.is_dir()
    identity = app_dir / "project.json"
    assert identity.is_file()
    assert json.loads(identity.read_text())["project_id"] == project_id

    assert not (workdir / ".git").exists()
    status = client.get(f"/projects/{project_id}/workflow")
    assert status.status_code == 200
    assert status.json()["status"] == "absent"


def test_create_rejects_an_empty_name(app: FastAPI) -> None:
    client = TestClient(app)
    assert client.post("/projects/", json={"name": ""}).status_code == 422


def test_patch_rejects_an_empty_name(app: FastAPI, db: Session) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))
    assert client.patch(f"/projects/{project.id}", json={"name": ""}).status_code == 422


def test_create_with_no_name_assigns_the_first_untitled_project(
    app: FastAPI, db: Session
) -> None:
    admin_user(db)
    client = TestClient(app)

    created = client.post("/projects/", json={})

    assert created.status_code == 201
    body = created.json()
    assert body["name"] == "Untitled project 1"
    assert body["name_is_default"] is True


def test_a_second_create_with_no_name_assigns_the_next_untitled_project(
    app: FastAPI, db: Session
) -> None:
    admin_user(db)
    client = TestClient(app)

    client.post("/projects/", json={})
    second = client.post("/projects/", json={})

    assert second.status_code == 201
    assert second.json()["name"] == "Untitled project 2"


def test_create_with_no_name_reuses_a_freed_untitled_number(
    app: FastAPI, db: Session
) -> None:
    """The lowest free N, not max+1, so deleting "Untitled project 1" makes a
    later create take that number again rather than skip to 3."""
    admin_user(db)
    client = TestClient(app)

    first = client.post("/projects/", json={}).json()
    client.post("/projects/", json={})
    client.delete(f"/projects/{first['id']}")

    third = client.post("/projects/", json={})

    assert third.status_code == 201
    assert third.json()["name"] == "Untitled project 1"


def test_patch_with_a_name_clears_the_default_flag(app: FastAPI, db: Session) -> None:
    client = TestClient(app)
    admin_user(db)
    created = client.post("/projects/", json={}).json()
    assert created["name_is_default"] is True

    patched = client.patch(f"/projects/{created['id']}", json={"name": "renamed"})

    assert patched.status_code == 200
    assert patched.json()["name_is_default"] is False


def test_apply_generated_project_name_refuses_once_the_flag_is_clear(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db), name="already named")

    result = apply_generated_project_name(db, project.id, "A generated name")

    assert result is None
    db.refresh(project)
    assert project.name == "already named"


def test_apply_generated_project_name_writes_and_clears_the_flag(
    app: FastAPI, db: Session
) -> None:
    admin_user(db)
    client = TestClient(app)
    created = client.post("/projects/", json={}).json()
    project = db.get(Project, uuid.UUID(created["id"]))

    result = apply_generated_project_name(db, project.id, "  A   generated   name  ")

    assert result == "A generated name"
    db.refresh(project)
    assert project.name == "A generated name"
    assert project.name_is_default is False


def test_apply_generated_project_name_leaves_updated_at_unmoved(
    app: FastAPI, db: Session
) -> None:
    client = TestClient(app)
    admin_user(db)
    created = client.post("/projects/", json={}).json()
    project = db.get(Project, uuid.UUID(created["id"]))
    prior_updated_at = project.updated_at

    result = apply_generated_project_name(db, project.id, "A generated name")

    assert result == "A generated name"
    db.refresh(project)
    assert project.updated_at == prior_updated_at


def test_apply_generated_project_name_loses_to_a_rename_in_flight(
    app: FastAPI, db: Session
) -> None:
    """The flag is re-read at write time, so a rename that lands while a
    naming call is still in flight wins over the generated name."""
    client = TestClient(app)
    admin_user(db)
    created = client.post("/projects/", json={}).json()
    project = db.get(Project, uuid.UUID(created["id"]))
    client.patch(f"/projects/{created['id']}", json={"name": "renamed by user"})
    # The patch above committed through the route's own session; expire this
    # session's cached copy so the guard's `db.get` re-reads the fresh row.
    db.expire_all()

    result = apply_generated_project_name(db, project.id, "A generated name")

    assert result is None
    db.refresh(project)
    assert project.name == "renamed by user"


def test_patch_clears_the_description_with_an_explicit_null(
    app: FastAPI, db: Session
) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))
    project.description = "notes"
    db.commit()

    patched = client.patch(f"/projects/{project.id}", json={"description": None})

    assert patched.status_code == 200
    assert patched.json()["description"] is None


def test_patch_leaves_an_absent_description_alone(app: FastAPI, db: Session) -> None:
    client = TestClient(app)
    project = add_project(db, admin_user(db))
    project.description = "notes"
    db.commit()

    patched = client.patch(f"/projects/{project.id}", json={"name": "renamed"})

    assert patched.status_code == 200
    assert patched.json()["description"] == "notes"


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

    with caplog.at_level(logging.INFO, logger="pypsa_app.backend.audit"):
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

    with caplog.at_level(logging.INFO, logger="pypsa_app.backend.audit"):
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

    with caplog.at_level(logging.INFO, logger="pypsa_app.backend.audit"):
        res = TestClient(app).get(f"/projects/{project.id}")

    assert res.status_code == 200
    assert not [r for r in caplog.records if r.message == "admin.override"]


def test_admin_reading_an_instance_visible_project_is_audited_when_sharing_is_off(
    app: FastAPI,
    db: Session,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With the setting off, effective_role grants no implicit viewer, so an
    admin's GET is a genuine override, not a plain read of an open project."""
    project = add_project(db, add_user(db), instance_visible=True, name="open")
    authenticate_as(app, admin_user(db))
    monkeypatch.setattr(settings, "sharing_instance_visible_enabled", False)

    with caplog.at_level(logging.INFO, logger="pypsa_app.backend.audit"):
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

    assert client.get("/projects/").status_code == 401
    assert client.get(f"/projects/{project.id}").status_code == 401


def test_contents_lists_all_four_kinds(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    other = add_project(db, owner, name="other")
    network = add_network(db, project, name="in-net")
    run = add_run(db, project, workflow="in-wf")
    report = add_report(db, project, name="in-rep")
    session = add_session(db, owner, project, name="in-sess")
    add_network(db, other, name="other-net")

    res = TestClient(app).get(f"/projects/{project.id}/contents")

    assert res.status_code == 200
    body = res.json()
    assert len(body["networks"]) == 1
    network_body = body["networks"][0]
    assert network_body["created_at"]
    assert {k: v for k, v in network_body.items() if k != "created_at"} == {
        "id": str(network.id),
        "name": "in-net",
        "source_run_id": None,
    }
    assert len(body["runs"]) == 1
    run_body = body["runs"][0]
    assert run_body["created_at"]
    assert {k: v for k, v in run_body.items() if k != "created_at"} == {
        "id": str(run.id),
        "workflow": "in-wf",
        "configfile": None,
        "status": "QUEUED",
    }
    assert len(body["reports"]) == 1
    report_body = body["reports"][0]
    assert report_body["created_at"]
    assert report_body["updated_at"]
    assert {
        k: v for k, v in report_body.items() if k not in {"created_at", "updated_at"}
    } == {"id": str(report.id), "name": "in-rep", "network_ids": []}
    assert body["sessions"] == [{"id": str(session.id), "name": "in-sess"}]


def test_contents_lists_networks_newest_first(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    older = add_network(db, project, name="older-net")
    older.created_at = utcnow() - timedelta(minutes=10)
    db.commit()
    newer = add_network(db, project, name="newer-net")

    res = TestClient(app).get(f"/projects/{project.id}/contents")

    assert res.status_code == 200
    assert [entry["id"] for entry in res.json()["networks"]] == [
        str(newer.id),
        str(older.id),
    ]


def test_contents_lists_runs_and_reports_newest_first(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    older_run = add_run(db, project, workflow="older-wf")
    older_run.created_at = utcnow() - timedelta(minutes=10)
    older_report = add_report(db, project, name="older-rep")
    older_report.created_at = utcnow() - timedelta(minutes=10)
    db.commit()
    newer_run = add_run(db, project, workflow="newer-wf")
    newer_report = add_report(db, project, name="newer-rep")

    res = TestClient(app).get(f"/projects/{project.id}/contents")

    assert res.status_code == 200
    body = res.json()
    assert [entry["id"] for entry in body["runs"]] == [
        str(newer_run.id),
        str(older_run.id),
    ]
    assert [entry["id"] for entry in body["reports"]] == [
        str(newer_report.id),
        str(older_report.id),
    ]


FIGURE_JSON = json.dumps(
    {
        "version": 1,
        "option": {"series": [{"type": "bar", "data": [1, 2, 3]}]},
        "datasets": {},
    }
).encode()


def _bundle(project: Project, networks: list[uuid.UUID] | str) -> str:
    return create_bundle(
        project,
        figure_json=FIGURE_JSON,
        script="print(1)",
        meta=FigureMeta(title="Chart", networks=networks),
    )


def _report_with(db: Session, project: Project, body: str) -> Report:
    report = add_report(db, project)
    write_report_file(project, report.id, body)
    return report


def _contents(app: FastAPI, project: Project) -> dict:
    res = TestClient(app).get(f"/projects/{project.id}/contents")
    assert res.status_code == 200
    return res.json()


def _report_network_ids(app: FastAPI, project: Project, report: Report) -> list[str]:
    [entry] = [
        r for r in _contents(app, project)["reports"] if r["id"] == str(report.id)
    ]
    return entry["network_ids"]


def test_contents_promoted_network_carries_its_run_id(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    network = _add_network_row(db, project, source_run_id=run.id)

    [entry] = _contents(app, project)["networks"]

    assert entry["id"] == str(network.id)
    assert entry["source_run_id"] == str(run.id)


def test_contents_network_source_run_id_is_null_for_uploads_and_deleted_runs(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    upload = _add_network_row(db, project, name="upload")
    promoted = _add_network_row(db, project, name="promoted", source_run_id=run.id)
    # SQLite leaves foreign keys off by default; the SET NULL is the schema's.
    db.execute(text("PRAGMA foreign_keys=ON"))
    db.delete(run)
    db.commit()
    db.expire_all()

    by_id = {n["id"]: n for n in _contents(app, project)["networks"]}

    assert by_id[str(upload.id)]["source_run_id"] is None
    assert by_id[str(promoted.id)]["source_run_id"] is None


def test_contents_report_lists_the_networks_of_its_figures(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    first = _add_network_row(db, project, name="a")
    second = _add_network_row(db, project, name="b")
    figure_id = _bundle(project, [first.id, second.id])
    report = _report_with(db, project, f'::figure{{id="{figure_id}"}}\n')

    assert _report_network_ids(app, project, report) == [str(first.id), str(second.id)]


def test_contents_report_lists_the_networks_of_its_charts(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    first = _add_network_row(db, project, name="a")
    second = _add_network_row(db, project, name="b")
    chart = Chart(
        project_id=project.id,
        recipe="statistics",
        params={},
        network_ids=[str(second.id), str(first.id)],
        meta={},
    )
    db.add(chart)
    db.commit()
    report = _report_with(db, project, f'::chart{{id="{chart.id.hex}"}}\n')

    assert _report_network_ids(app, project, report) == [str(second.id), str(first.id)]


def test_contents_report_lists_inline_network_refs(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    network = _add_network_row(db, project)
    report = _report_with(db, project, f'See :network{{id="{network.id}"}} here.')

    assert _report_network_ids(app, project, report) == [str(network.id)]


def test_contents_report_unions_figure_and_inline_networks_without_duplicates(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    first = _add_network_row(db, project, name="a")
    second = _add_network_row(db, project, name="b")
    figure_id = _bundle(project, [first.id])
    body = (
        f'::figure{{id="{figure_id}"}}\n\n'
        f':network{{id="{first.id}"}} and :network{{id="{second.id}"}} '
        f':network{{id="{second.id}"}}\n'
    )
    report = _report_with(db, project, body)

    assert _report_network_ids(app, project, report) == [str(first.id), str(second.id)]


def test_contents_custom_figure_contributes_no_networks(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    figure_id = _bundle(project, "custom")
    report = _report_with(db, project, f'::figure{{id="{figure_id}"}}\n')

    assert _report_network_ids(app, project, report) == []


def test_contents_report_drops_foreign_deleted_and_malformed_refs(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    foreign = _add_network_row(db, add_project(db, owner, name="other"))
    deleted = _add_network_row(db, project, name="gone")
    deleted_id = deleted.id
    db.delete(deleted)
    db.commit()
    body = (
        f':network{{id="{foreign.id}"}} :network{{id="{deleted_id}"}} '
        ':network{id="not-a-uuid"}'
    )
    report = _report_with(db, project, body)

    assert _report_network_ids(app, project, report) == []


def test_contents_report_without_figures_or_refs_has_no_networks(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    report = _report_with(db, project, "just prose\n")

    assert _report_network_ids(app, project, report) == []


def test_contents_report_ignores_a_figure_without_a_bundle(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    report = _report_with(db, project, f'::figure{{id="{"a" * 32}"}}\n')

    assert _report_network_ids(app, project, report) == []


def test_contents_report_matches_figure_directives_with_attributes(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    first = _add_network_row(db, project, name="a")
    second = _add_network_row(db, project, name="b")
    one = _bundle(project, [first.id])
    two = _bundle(project, [second.id])
    body = (
        f'::figure{{caption="Total cost" id="{one}"}}\n\n'
        f'::figure{{id="{two}" width="1/2" title="T"}}\n'
    )
    report = _report_with(db, project, body)

    assert _report_network_ids(app, project, report) == [str(first.id), str(second.id)]


def test_contents_report_network_ids_follow_document_order(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    inline = _add_network_row(db, project, name="inline")
    figured = _add_network_row(db, project, name="figured")
    figure_id = _bundle(project, [figured.id])
    body = f':network{{id="{inline.id}"}}\n\n::figure{{id="{figure_id}"}}\n'
    report = _report_with(db, project, body)

    assert _report_network_ids(app, project, report) == [
        str(inline.id),
        str(figured.id),
    ]


def test_contents_report_skips_a_bundle_without_meta(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    network = _add_network_row(db, project)
    figure_id = _bundle(project, [network.id])
    (project_figure_dir(project, figure_id) / "meta.json").unlink()
    report = _report_with(db, project, f'::figure{{id="{figure_id}"}}\n')

    assert _report_network_ids(app, project, report) == []


def test_delete_takes_the_whole_project_with_it(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    network = add_network(db, project)
    run = add_run(db, project)
    report = add_report(db, project)
    session = add_session(db, owner, project)
    network_record = Path(network.record_path)
    project_workdir = project_dir(project)
    project_workdir.mkdir(parents=True, exist_ok=True)
    network_id, run_id, report_id = network.id, run.id, report.id
    session_id, project_id = session.id, project.id

    res = TestClient(app).delete(f"/projects/{project_id}")

    assert res.status_code == 200
    with new_session() as fresh:
        assert fresh.get(Network, network_id) is None
        assert fresh.get(Run, run_id) is None
        assert fresh.get(Report, report_id) is None
        assert fresh.get(AgentSession, session_id) is None
        assert fresh.get(Project, project_id) is None
    assert not network_record.exists()
    assert not project_workdir.exists()


def _explode_after_delete(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(doomed: Project) -> None:
        session = object_session(doomed)
        assert session is not None
        session.delete(doomed)
        msg = "disk gone"
        raise RuntimeError(msg)

    monkeypatch.setattr(project_service, "delete_project_dir", explode)


def test_delete_failing_mid_cascade_answers_500_with_request_id(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = add_project(db, admin_user(db))
    project_id = project.id
    _explode_after_delete(monkeypatch)

    res = TestClient(app, raise_server_exceptions=False).delete(
        f"/projects/{project_id}"
    )

    assert res.status_code == 500
    body = res.json()
    assert body["detail"] == "An internal server error occurred"
    assert "request_id" in body
    with new_session() as fresh:
        assert fresh.get(Project, project_id) is not None


def test_delete_cascade_rolls_back_pending_state_on_failure(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = add_project(db, admin_user(db))
    _explode_after_delete(monkeypatch)

    with pytest.raises(RuntimeError, match="disk gone"):
        asyncio.run(project_service.delete_project_cascade(project, db, MagicMock()))

    assert not db.deleted
    assert not db.new
    assert not db.dirty


def test_delete_of_a_registered_project_still_removes_its_report_files(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """A registered directory's own tree is never touched by delete (it
    belongs to the user), but a report's file lives in the app-owned
    `.pypsa-app/` inside it regardless, and would otherwise outlive its row."""
    owner = admin_user(db)
    project = add_project(db, owner)
    project.path = str(tmp_path)
    db.commit()
    report = add_report(db, project)
    write_report_file(project, report.id, "body")
    path = report_file_path(project, report.id)
    assert path.is_file()

    res = TestClient(app).delete(f"/projects/{project.id}")

    assert res.status_code == 200
    assert not path.exists()
    assert tmp_path.exists()  # the registered directory itself is untouched


def test_delete_leaves_everything_outside_the_project_alone(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    other = add_project(db, owner, name="other")
    add_network(db, project)
    elsewhere = add_network(db, other, name="elsewhere")
    loose_run = add_run(db, other)
    loose_report = add_report(db, other)
    loose_session = add_session(db, owner, other)

    res = TestClient(app).delete(f"/projects/{project.id}")

    assert res.status_code == 200
    with new_session() as fresh:
        assert fresh.get(Network, elsewhere.id) is not None
        assert fresh.get(Run, loose_run.id) is not None
        assert fresh.get(Report, loose_report.id) is not None
        assert fresh.get(AgentSession, loose_session.id) is not None
        assert fresh.get(Project, other.id) is not None


def test_contents_of_a_strangers_private_project_is_404(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, add_user(db))
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(f"/projects/{project.id}/contents")

    assert res.status_code == 404


def test_pending_user_gets_403(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db, status=UserStatus.PENDING))

    res = TestClient(app).get("/projects/")

    assert res.status_code == 403


def test_read_only_user_can_browse_public_project_workdir(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, add_user(db), instance_visible=True)
    dest = project_dir(project) / "results" / "out.csv"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(b"data")
    authenticate_as(app, add_user(db))

    res = TestClient(app).get(
        f"/projects/{project.id}/workdir", params={"path": "results"}
    )

    assert res.status_code == 200
    body = res.json()
    assert body["path"] == "results"
    assert "results/out.csv" in [e["path"] for e in body["entries"]]


def test_read_only_user_cannot_upload_to_public_project(
    app: FastAPI, db: Session
) -> None:
    """A viewer role from instance_visible cannot upload, which needs EDITOR."""
    project = add_project(db, add_user(db), instance_visible=True)
    authenticate_as(app, add_user(db))

    res = TestClient(app).post(
        f"/projects/{project.id}/workdir/files",
        data={"path": "a.txt"},
        files={"file": ("a.txt", b"x", "text/plain")},
    )

    assert res.status_code == 403


def test_read_only_user_cannot_promote_in_public_project(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, add_user(db), instance_visible=True)
    authenticate_as(app, add_user(db))

    res = TestClient(app).post(
        f"/projects/{project.id}/promote",
        json={"path": "results/net.nc"},
    )

    assert res.status_code == 403


def test_upload_over_the_limit_is_a_413(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    project.workflow_sha = "a" * 40
    db.commit()
    mark_checkout(project_dir(project))
    monkeypatch.setattr(settings, "max_upload_size_mb", 1)

    res = TestClient(app).post(
        f"/projects/{project.id}/workdir/files",
        data={"path": "big.bin"},
        files={
            "file": (
                "big.bin",
                b"x" * (2 * 1024 * 1024),
                "application/octet-stream",
            )
        },
    )

    assert res.status_code == 413, res.text
    assert not (project_dir(project) / "big.bin").exists()


def test_promote_route_appends_the_path_to_an_unsupported_suffix(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    dest = project_dir(project) / "results" / "notes.txt"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text("not a network")

    res = TestClient(app).post(
        f"/projects/{project.id}/promote", json={"path": "results/notes.txt"}
    )

    assert res.status_code == 422, res.text
    assert "got: results/notes.txt" in res.json()["detail"]


def _promote_run(
    app: FastAPI, db: Session, nc_file: Path, *, kind: str, foreign: bool = False
) -> tuple[AgentSession, Response]:
    owner = admin_user(db)
    project = add_project(db, owner)
    session = add_session(db, owner, project)
    session.skills = ["study"]
    run = add_run(db, add_project(db, owner) if foreign else project)
    run.kind = kind
    run.status = RunStatus.COMPLETED
    run.agent_session_id = session.id
    db.commit()
    dest = project_dir(project) / "results" / "net.nc"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(nc_file.read_bytes())

    res = TestClient(app).post(
        f"/projects/{project.id}/promote",
        json={"path": "results/net.nc", "run_id": str(run.id)},
    )

    db.expire_all()
    return db.get(AgentSession, session.id), res


def test_promote_of_a_bundle_run_closes_the_study(
    app: FastAPI, db: Session, nc_file: Path
) -> None:
    session, res = _promote_run(app, db, nc_file, kind="bundle")

    assert res.status_code == 201
    assert session.skills == []


def test_promote_of_a_plain_run_keeps_the_study(
    app: FastAPI, db: Session, nc_file: Path
) -> None:
    session, res = _promote_run(app, db, nc_file, kind="study")

    assert res.status_code == 201
    assert session.skills == ["study"]


def test_promote_with_a_run_from_another_project_is_422(
    app: FastAPI, db: Session, nc_file: Path
) -> None:
    session, res = _promote_run(app, db, nc_file, kind="bundle", foreign=True)

    assert res.status_code == 422
    assert "run does not belong to this project" in res.json()["detail"]
    assert session.skills == ["study"]


def test_promote_under_a_credential_creates_a_network_with_provenance(
    app: FastAPI, db: Session, nc_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    run = add_run(db, project)
    run.status = RunStatus.COMPLETED
    db.commit()
    dest = project_dir(project) / "results" / "net.nc"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(nc_file.read_bytes())
    bearer_identity(app, monkeypatch)

    res = TestClient(app).post(
        f"/projects/{project.id}/promote",
        json={"path": "results/net.nc", "run_id": str(run.id)},
        headers=credential_headers(owner, project),
    )

    assert res.status_code == 201, res.text
    body = res.json()
    network = db.get(Network, uuid.UUID(body["id"]))
    assert network is not None
    assert network.project_id == project.id
    assert network.source_run_id == run.id
    assert body["rename_note"] is None


def test_promote_under_a_credential_reports_the_suffixed_names(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    clashing_network_file(project_dir(project) / "results" / "eur.nc")
    bearer_identity(app, monkeypatch)

    res = TestClient(app).post(
        f"/projects/{project.id}/promote",
        json={"path": "results/eur.nc"},
        headers=credential_headers(owner, project),
    )

    assert res.status_code == 201, res.text
    assert res.json()["rename_note"] == (
        "3 clashing names were suffixed with their component type: "
        "Link 1, Load 1, Store 1."
    )


def test_promote_under_a_credential_is_409_while_a_run_is_live(
    app: FastAPI, db: Session, nc_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    run = add_run(db, project)
    run.status = RunStatus.RUNNING
    db.commit()
    dest = project_dir(project) / "results" / "net.nc"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(nc_file.read_bytes())
    bearer_identity(app, monkeypatch)

    res = TestClient(app).post(
        f"/projects/{project.id}/promote",
        json={"path": "results/net.nc"},
        headers=credential_headers(owner, project),
    )

    assert res.status_code == 409, res.text
    assert res.json()["code"] == "run_in_progress"
    assert res.json()["run_id"] == str(run.id)


def test_promote_of_a_bundle_run_under_a_credential_closes_the_study(
    app: FastAPI, db: Session, nc_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    session = add_session(db, owner, project)
    session.skills = ["study"]
    run = add_run(db, project)
    run.kind = "bundle"
    run.status = RunStatus.COMPLETED
    run.agent_session_id = session.id
    db.commit()
    dest = project_dir(project) / "results" / "net.nc"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(nc_file.read_bytes())
    bearer_identity(app, monkeypatch)

    res = TestClient(app).post(
        f"/projects/{project.id}/promote",
        json={"path": "results/net.nc", "run_id": str(run.id)},
        headers=credential_headers(owner, project),
    )

    assert res.status_code == 201, res.text
    db.expire_all()
    assert db.get(AgentSession, session.id).skills == []


def test_clone_workflow_with_empty_body_falls_back_to_the_default_workflow(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    calls: list[dict] = []

    async def fake_queue_task(flow, *, owner, db, **kwargs):
        calls.append(kwargs)
        return TaskQueuedResponse(task_id="fake-task-id", status_url="/fake")

    monkeypatch.setattr(projects_module, "queue_task", fake_queue_task)

    res = TestClient(app).post(f"/projects/{project.id}/workflow", json={})

    assert res.status_code == 202, res.text
    assert calls == [
        {
            "label": "Workflow clone",
            "tags": [WORKFLOW_CLONE_TAG, project_tag(project.id)],
            "project_id": str(project.id),
            "url": default_workflow_url(),
            "ref": PROFILES["pypsa-eur"].pinned_ref,
        }
    ]
    # Nothing lands on the row until an actual clone completes (the stub
    # above never runs the flow), so the project stays unpinned meanwhile.
    db.refresh(project)
    assert project.workflow_url is None


def test_clone_workflow_with_explicit_workflow_and_no_ref_queues_ref_none(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """default_workflow_ref only fills in for the fallback-to-default-repo case."""
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    calls: list[dict] = []

    async def fake_queue_task(flow, *, owner, db, **kwargs):
        calls.append(kwargs)
        return TaskQueuedResponse(task_id="fake-task-id", status_url="/fake")

    monkeypatch.setattr(projects_module, "queue_task", fake_queue_task)

    res = TestClient(app).post(
        f"/projects/{project.id}/workflow",
        json={"workflow": "https://example.com/study.git"},
    )

    assert res.status_code == 202, res.text
    assert calls == [
        {
            "label": "Workflow clone",
            "tags": [WORKFLOW_CLONE_TAG, project_tag(project.id)],
            "project_id": str(project.id),
            "url": "https://example.com/study.git",
            "ref": None,
        }
    ]


def test_clone_workflow_on_a_registered_project_is_409(
    app: FastAPI, db: Session, tmp_path: Path
) -> None:
    """A registered project runs its own checkout in place; the app must
    never clone into a directory that belongs to the user."""
    owner = add_user(db)
    project = add_project(db, owner)
    project.path = str(tmp_path / "checkout")
    db.commit()
    authenticate_as(app, owner)

    res = TestClient(app).post(
        f"/projects/{project.id}/workflow",
        json={"workflow": "https://example.com/study.git"},
    )

    assert res.status_code == 409, res.text
    assert "own checkout" in res.json()["detail"]


@pytest.mark.prefect
def test_clone_workflow_second_post_once_ready_is_409(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    def fake_clone_repo(_url: str, dest: Path, _ref: str | None = None) -> None:
        _init_git_repo(dest)

    monkeypatch.setattr(workdir_git, "clone_repo", fake_clone_repo)
    project_id = project.id

    clone_workflow(project_id=project_id, url="https://example.com/study.git", ref=None)
    client = TestClient(app)

    res = client.post(
        f"/projects/{project.id}/workflow",
        json={"workflow": "https://github.com/other/repo"},
    )

    assert res.status_code == 409, res.text
    assert res.json()["code"] == ErrorCode.WORKFLOW_READY


@pytest.mark.prefect
def test_clone_workflow_post_while_cloning_is_a_conflict(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    started = threading.Event()
    release = threading.Event()

    def slow_clone(**_kwargs: object) -> str:
        started.set()
        release.wait(timeout=10)
        return "deadbeef"

    monkeypatch.setattr(flows_module, "clone_workflow", slow_clone)
    client = TestClient(app)

    try:
        first = client.post(
            f"/projects/{project.id}/workflow",
            json={"workflow": "https://example.com/study.git"},
        )
        assert first.status_code == 202, first.text
        assert started.wait(timeout=10)

        second = client.post(
            f"/projects/{project.id}/workflow",
            json={"workflow": "https://example.com/study.git"},
        )
    finally:
        release.set()

    assert second.status_code == 409, second.text
    assert second.json()["code"] == ErrorCode.WORKFLOW_NOT_READY


def _init_git_repo(dest: Path) -> None:
    """A real, throwaway git repo at ``dest``, standing in for a landed clone."""
    dest.mkdir(parents=True, exist_ok=True)
    git("init", "-b", "main", cwd=dest)
    git("commit", "--allow-empty", "-m", "i", cwd=dest)
    (dest / ".git" / "info" / "exclude").write_text(".pypsa-app/\n")


@pytest.mark.prefect
def test_clone_workflow_failure_reports_failed_with_nothing_persisted(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    def boom(_url: str, _dest: Path, _ref: str | None = None) -> None:
        msg = "repository not found"
        raise GitError(msg)

    monkeypatch.setattr(workdir_git, "clone_repo", boom)
    client = TestClient(app)

    res = client.post(
        f"/projects/{project.id}/workflow",
        json={"workflow": "https://example.invalid/study.git"},
    )
    assert res.status_code == 202, res.text

    def _status() -> dict | None:
        status = client.get(f"/projects/{project.id}/workflow")
        body = status.json()
        return body if body["status"] == "failed" else None

    body = wait_for(
        _status, timeout=20, interval=0.05, message="the failed clone never reported"
    )
    assert body["error"] == "repository not found"

    # Nothing ever wrote to the row: clone_workflow raises before its own
    # write step, so a failed attempt leaves the project exactly as it was.
    db.refresh(project)
    assert project.workflow_url is None
    assert project.workflow_sha is None


@pytest.mark.prefect
def test_clone_workflow_retry_after_a_failure_lands_ready(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    calls = {"n": 0}

    def flaky_clone(_url: str, dest: Path, _ref: str | None = None) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            msg = "repository not found"
            raise GitError(msg)
        _init_git_repo(dest)

    monkeypatch.setattr(workdir_git, "clone_repo", flaky_clone)
    client = TestClient(app)

    first = client.post(
        f"/projects/{project.id}/workflow",
        json={"workflow": "https://example.invalid/study.git"},
    )
    assert first.status_code == 202, first.text

    def _failed() -> bool | None:
        status = client.get(f"/projects/{project.id}/workflow")
        return True if status.json()["status"] == "failed" else None

    wait_for(_failed, timeout=20, interval=0.05, message="clone never reported failed")

    retry = client.post(
        f"/projects/{project.id}/workflow",
        json={"workflow": "https://example.invalid/study.git"},
    )
    assert retry.status_code == 202, retry.text

    def _ready() -> bool | None:
        status = client.get(f"/projects/{project.id}/workflow")
        return True if status.json()["status"] == "ready" else None

    wait_for(
        _ready, timeout=20, interval=0.05, message="the retried clone never landed"
    )

    final = client.get(f"/projects/{project.id}/workflow")
    assert final.json()["status"] == "ready"
    assert final.json()["error"] is None


def test_clone_workflow_queue_task_failure_is_a_500_with_nothing_persisted(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)

    async def boom_queue_task(flow, *, owner, db, **kwargs):
        msg = "submission failed"
        raise RuntimeError(msg)

    monkeypatch.setattr(projects_module, "queue_task", boom_queue_task)
    client = TestClient(app, raise_server_exceptions=False)

    res = client.post(
        f"/projects/{project.id}/workflow",
        json={"workflow": "https://example.invalid/study.git"},
    )
    assert res.status_code == 500, res.text

    db.refresh(project)
    assert project.workflow_url is None

    status = client.get(f"/projects/{project.id}/workflow")
    assert status.json()["status"] == "absent"


def test_browse_of_a_non_absolute_path_is_a_422(app: FastAPI) -> None:
    res = TestClient(app).get("/projects/browse", params={"path": "relative/path"})

    assert res.status_code == 422, res.text


def test_browse_of_a_missing_directory_is_a_404(app: FastAPI, tmp_path: Path) -> None:
    res = TestClient(app).get(
        "/projects/browse", params={"path": str(tmp_path / "does-not-exist")}
    )

    assert res.status_code == 404, res.text


# --- sharing_instance_visible_enabled --------------------------------------


def test_instance_visible_project_is_404_to_a_stranger_when_the_setting_is_off(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = add_project(db, add_user(db), instance_visible=True)
    authenticate_as(app, add_user(db))
    client = TestClient(app)

    assert client.get(f"/projects/{project.id}").status_code == 200

    monkeypatch.setattr(settings, "sharing_instance_visible_enabled", False)

    assert client.get(f"/projects/{project.id}").status_code == 404


def test_list_omits_an_instance_visible_project_when_the_setting_is_off(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    stranger = add_user(db)
    add_project(db, stranger, instance_visible=True, name="theirs-public")
    caller = add_user(db)
    add_project(db, caller, name="mine")
    authenticate_as(app, caller)
    monkeypatch.setattr(settings, "sharing_instance_visible_enabled", False)

    res = TestClient(app).get("/projects/")

    assert res.status_code == 200
    assert {p["name"] for p in res.json()["data"]} == {"mine"}


def test_patch_setting_instance_visible_is_422_when_disabled_description_still_works(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)
    monkeypatch.setattr(settings, "sharing_instance_visible_enabled", False)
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
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner, instance_visible=True)
    monkeypatch.setattr(settings, "sharing_instance_visible_enabled", False)

    res = TestClient(app).get(f"/projects/{project.id}")

    assert res.status_code == 200
    assert res.json()["instance_visible"] is False
    db.refresh(project)
    assert project.instance_visible is True


# --- scoped credential --------------------------------------------------------


def test_promote_is_marked_for_scoped_credentials(app: FastAPI, db: Session) -> None:
    """A credential reaches promote; the marked route then fails on its own
    validation (422), not on the credential gate (403)."""
    owner = add_user(db)
    project = add_project(db, owner)

    # Same app instance, real bearer resolution.
    mp = pytest.MonkeyPatch()
    try:
        bearer_identity(app, mp)
        res = TestClient(app).post(
            f"/projects/{project.id}/promote",
            json={},
            headers=credential_headers(owner, project),
        )
    finally:
        mp.undo()

    assert res.status_code == 422, res.text


def test_a_credential_for_another_project_cannot_read_workflow(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    mine = add_project(db, owner)
    other = add_project(db, owner)

    mp = pytest.MonkeyPatch()
    try:
        bearer_identity(app, mp)
        res = TestClient(app).get(
            f"/projects/{other.id}/workflow",
            headers=credential_headers(owner, mine),
        )
    finally:
        mp.undo()

    assert res.status_code == 404
