"""Report CRUD and the rules that are easy to get wrong.

A report always lives in a project, and read/write access follows the caller's
role on it. VIEWER reads, EDITOR creates, saves, and deletes. The row is
metadata plus a concurrency token. The markdown body lives in a workdir file.
"""

import uuid
from datetime import UTC, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

import pypsa_app.backend.services.reports.document as report_service
from pypsa_app.backend.api.routes.reports import router as reports_router
from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import Project, ProjectRole, Report, User
from pypsa_app.backend.schemas.report import REPORT_TEXT_MAX
from pypsa_app.backend.workdir.paths import read_report_file, report_file_path
from tests.helpers.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
    editor_access,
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


@pytest.fixture
def project(db: Session) -> Project:
    """A project owned by the caller the app fixture authenticates as."""
    return add_project(db, caller(db))


def create(client: TestClient, project: Project, **body) -> dict:
    res = client.post(
        "/reports/",
        json={"name": "Overview", "project_id": str(project.id), **body},
    )
    assert res.status_code == 201, res.text
    return res.json()


# ---------------------------------------------------------------------------
# Create
# ---------------------------------------------------------------------------


def test_create_writes_the_markdown_file(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown="# Overview\nSome prose.")

    assert report["markdown"] == "# Overview\nSome prose."
    assert report["project_id"] == str(project.id)
    assert report["effective_role"] == "owner"

    row = db.get(Report, uuid.UUID(report["id"]))
    assert row is not None
    path = report_file_path(row.project, row.id)
    assert path.is_file()
    assert path.read_text() == "# Overview\nSome prose."


def test_create_without_markdown_yields_an_empty_file(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project)

    assert report["markdown"] == ""
    row = db.get(Report, uuid.UUID(report["id"]))
    assert row is not None
    assert report_file_path(row.project, row.id).read_text() == ""


def test_creating_without_a_project_is_422(client: TestClient) -> None:
    res = client.post("/reports/", json={"name": "Loose"})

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


def test_a_failed_file_write_during_create_leaves_no_committed_row(
    client: TestClient, db: Session, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row is flushed, not committed, before the file write: a write
    failure must roll the transaction back rather than leave a committed row
    with no file behind it."""

    def boom(*args: object, **kwargs: object) -> None:
        msg = "disk full"
        raise OSError(msg)

    monkeypatch.setattr(report_service, "write_report_file", boom)

    with pytest.raises(OSError, match="disk full"):
        client.post(
            "/reports/",
            json={"name": "Boom", "project_id": str(project.id), "markdown": "x"},
        )

    count = db.scalar(
        select(func.count()).select_from(Report).where(Report.project_id == project.id)
    )
    assert count == 0


# ---------------------------------------------------------------------------
# Read
# ---------------------------------------------------------------------------


def test_the_unscoped_list_shows_every_readable_report(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    open_project = add_project(db, owner, instance_visible=True)
    public = create(client, open_project)
    private = create(client, add_project(db, owner))

    authenticate_as(app, add_user(db))
    visible = {r["id"] for r in client.get("/reports/").json()}

    assert public["id"] in visible
    assert private["id"] not in visible


def test_list_items_carry_no_markdown(
    client: TestClient, db: Session, project: Project
) -> None:
    create(client, project, markdown="# Body")

    res = client.get("/reports/")

    assert res.status_code == 200
    items = res.json()
    assert items
    assert all("markdown" not in item for item in items)


def test_a_report_is_readable_by_its_owner_but_not_a_stranger(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    report = create(client, add_project(db, owner), name="Mine")

    assert client.get(f"/reports/{report['id']}").status_code == 200
    authenticate_as(app, add_user(db))
    assert client.get(f"/reports/{report['id']}").status_code == 404


def test_a_stranger_cannot_read_a_report_in_a_private_project(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    project = add_project(db, owner)
    report = create(client, project)

    authenticate_as(app, add_user(db))
    assert client.get(f"/reports/{report['id']}").status_code == 404
    assert report["id"] not in {r["id"] for r in client.get("/reports/").json()}


def test_anyone_can_read_a_report_in_an_instance_visible_project(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    open_project = add_project(db, owner, instance_visible=True)
    report = create(client, open_project)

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


def test_a_row_whose_file_is_missing_reads_as_empty(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown="gone")
    row = db.get(Report, uuid.UUID(report["id"]))
    assert row is not None
    report_file_path(row.project, row.id).unlink()

    res = client.get(f"/reports/{report['id']}")

    assert res.status_code == 200
    assert res.json()["markdown"] == ""


def test_a_read_failure_other_than_missing_surfaces(
    client: TestClient, db: Session, project: Project
) -> None:
    """A directory where the file should be is not the self-healing "missing"
    case, `read_report_file` must let it raise rather than reading as empty."""
    report = create(client, project, markdown="x")
    row = db.get(Report, uuid.UUID(report["id"]))
    assert row is not None
    path = report_file_path(row.project, row.id)
    path.unlink()
    path.mkdir()

    with pytest.raises(IsADirectoryError):
        client.get(f"/reports/{report['id']}")


# ---------------------------------------------------------------------------
# Write
# ---------------------------------------------------------------------------


def test_a_save_carrying_the_current_token_wins(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown="old")

    res = client.put(
        f"/reports/{report['id']}",
        json={
            "updated_at": report["updated_at"],
            "name": "Renamed",
            "markdown": "new body",
        },
    )

    assert res.status_code == 200
    saved = res.json()
    assert saved["name"] == "Renamed"
    assert saved["markdown"] == "new body"
    assert saved["updated_at"] != report["updated_at"]

    row = db.get(Report, uuid.UUID(report["id"]))
    assert row is not None
    assert read_report_file(row.project, row.id) == "new body"


def test_a_save_carrying_an_aware_current_token_wins(
    client: TestClient, db: Session, project: Project
) -> None:
    """The stored token is naive UTC; a client that echoes it back with a
    zone must still match, or every save from such a client would 409."""
    report = create(client, project, markdown="old")
    aware_token = f"{report['updated_at']}+00:00"

    res = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": aware_token, "name": "Renamed"},
    )

    assert res.status_code == 200, res.text
    assert res.json()["name"] == "Renamed"


def _row(db: Session, project: Project) -> Report:
    created = report_service.create_report(db, editor_access(project), "R", "")
    row = report_service.load_report(db, created.id)
    assert row is not None
    return row


def test_lock_report_is_false_for_an_unknown_id_and_true_for_a_report(
    db: Session, project: Project
) -> None:
    report = _row(db, project)

    assert report_service.lock_report(db, report.id)
    assert not report_service.lock_report(db, uuid.uuid4())


def _delete_row_under(db: Session, report: Report) -> None:
    db.execute(delete(Report).where(Report.id == report.id))
    db.commit()


def test_a_save_on_a_report_deleted_under_it_is_not_found(
    db: Session, project: Project
) -> None:
    report = _row(db, project)
    token = report.updated_at
    _delete_row_under(db, report)

    with pytest.raises(NotFoundError):
        report_service.save_report(
            db, editor_access(project), report, expected=token, name="X", markdown=None
        )


def test_an_edit_on_a_report_deleted_under_it_is_not_found(
    db: Session, project: Project
) -> None:
    report = _row(db, project)
    _delete_row_under(db, report)

    with pytest.raises(NotFoundError):
        report_service.edit_report(db, editor_access(project), report, "", "text")


def test_is_current_treats_an_aware_token_as_the_naive_stored_value(
    db: Session, project: Project
) -> None:
    report = _row(db, project)
    aware = report.updated_at.replace(tzinfo=UTC)

    assert report_service.is_current(report, aware)


def test_is_current_rejects_a_mismatched_token(db: Session, project: Project) -> None:
    report = _row(db, project)
    stale = report.updated_at - timedelta(seconds=1)

    assert not report_service.is_current(report, stale)


def test_a_save_rewrites_file_bytes_on_disk(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown="old")
    row = db.get(Report, uuid.UUID(report["id"]))
    assert row is not None
    path = report_file_path(row.project, row.id)

    client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "markdown": "rewritten"},
    )

    assert path.read_text() == "rewritten"


def test_a_save_on_a_stale_token_is_refused_and_hands_back_the_current_report(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown="v0")
    stale = report["updated_at"]

    first = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": stale, "name": "First", "markdown": "v1"},
    )
    assert first.status_code == 200

    second = client.put(
        f"/reports/{report['id']}", json={"updated_at": stale, "name": "Second"}
    )

    assert second.status_code == 409
    current = second.json()["report"]
    assert current["name"] == "First"
    assert current["markdown"] == "v1"
    assert current["updated_at"] == first.json()["updated_at"]
    assert second.json()["code"] == "report_conflict"


def test_save_and_edit_past_the_text_limit_are_unprocessable(
    db: Session, project: Project
) -> None:
    report = _row(db, project)
    access = editor_access(project)
    long = "x" * (REPORT_TEXT_MAX + 1)

    with pytest.raises(UnprocessableError, match="markdown must be 0 to 200000"):
        report_service.save_report(
            db, access, report, expected=report.updated_at, name=None, markdown=long
        )
    with pytest.raises(UnprocessableError, match="new_string"):
        report_service.edit_report(db, access, report, "", long)
    with pytest.raises(UnprocessableError, match="old_string"):
        report_service.edit_report(db, access, report, long, "x")


def test_two_saves_in_the_same_second_get_distinct_tokens(
    client: TestClient, db: Session, project: Project
) -> None:
    """Sub-second fidelity is what makes updated_at usable as the token at all."""
    report = create(client, project)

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


def test_a_save_omitting_markdown_leaves_the_file_alone(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown="kept")

    res = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "name": "Renamed"},
    )

    assert res.json()["markdown"] == "kept"


def test_a_stranger_cannot_write_a_report_they_can_read(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    open_project = add_project(db, owner, instance_visible=True)
    report = create(client, open_project)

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
    report = create(client, project)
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
    other = add_project(db, caller(db))
    create(client, project, name="Inside")
    create(client, other, name="Elsewhere")

    res = client.get(
        "/reports/",
        params={
            "filter_q": f'{{"type":"in","field":"project","values":["{project.id}"]}}'
        },
    )

    assert [r["name"] for r in res.json()] == ["Inside"]


def test_delete_removes_the_file_and_row(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown="bye")
    row = db.get(Report, uuid.UUID(report["id"]))
    assert row is not None
    path = report_file_path(row.project, row.id)
    assert path.is_file()

    assert client.delete(f"/reports/{report['id']}").status_code == 200

    assert client.get(f"/reports/{report['id']}").status_code == 404
    assert not path.exists()


def test_delete_commits_the_row_before_removing_the_file(
    client: TestClient, db: Session, project: Project, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Row delete and commit happen first, then the file: by the time the file
    removal runs the delete has already succeeded, so a failure there is
    best-effort (logged, not raised) rather than turning a committed delete
    into a 500."""
    report = create(client, project, markdown="bye")
    report_id = uuid.UUID(report["id"])

    def boom(*args: object, **kwargs: object) -> None:
        msg = "cannot unlink"
        raise OSError(msg)

    monkeypatch.setattr(report_service, "delete_report_file", boom)

    res = client.delete(f"/reports/{report['id']}")

    assert res.status_code == 200
    assert db.get(Report, report_id) is None


def test_a_stranger_cannot_delete_someone_elses_report(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    open_project = add_project(db, owner, instance_visible=True)
    report = create(client, open_project)

    authenticate_as(app, add_user(db))
    assert client.delete(f"/reports/{report['id']}").status_code == 403
