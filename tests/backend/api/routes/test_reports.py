"""Report CRUD and the rules that are easy to get wrong.

A report always lives in a project, and read/write access follows the caller's
role on it. VIEWER reads, EDITOR creates, saves, and deletes. The row is
the metadata, the markdown body and a concurrency token.
"""

import uuid
from datetime import UTC, timedelta

import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete
from sqlalchemy.orm import Session

import pypsa_app.backend.services.reports.document as report_service
from pypsa_app.backend.api.routes.reports import router as reports_router
from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import (
    Project,
    ProjectRole,
    Report,
    User,
)
from pypsa_app.backend.schemas.report import REPORT_TEXT_MAX
from pypsa_app.backend.services.projects.project import project_contents_response
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
    editor_access,
)


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((reports_router, "/reports"),)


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


def test_create_stores_the_body_on_the_row(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown="# Overview\nSome prose.")

    assert report["markdown"] == "# Overview\nSome prose."
    assert report["project_id"] == str(project.id)
    assert report["effective_role"] == "owner"

    row = db.get(Report, uuid.UUID(report["id"]))
    assert row is not None
    assert row.markdown == "# Overview\nSome prose."


def test_create_without_markdown_stores_an_empty_body(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project)

    assert report["markdown"] == ""
    row = db.get(Report, uuid.UUID(report["id"]))
    assert row is not None
    assert row.markdown == ""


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
    assert row.markdown == "new body"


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


def test_a_save_omitting_markdown_leaves_the_body_alone(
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


def test_delete_leaves_no_report_row(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown="bye")
    report_id = uuid.UUID(report["id"])

    assert client.delete(f"/reports/{report['id']}").status_code == 200

    assert client.get(f"/reports/{report['id']}").status_code == 404
    db.expire_all()
    assert db.get(Report, report_id) is None


@pytest.mark.parametrize(
    ("method", "suffix"),
    [
        ("post", "/run"),
        ("post", "/run/stop"),
        ("get", "/outputs"),
        ("delete", "/outputs"),
    ],
)
def test_the_cell_routes_are_gone(
    client: TestClient, project: Project, method: str, suffix: str
) -> None:
    report = create(client, project, markdown="```{python}\nprint(1)\n```")

    res = client.request(method, f"/reports/{report['id']}{suffix}")

    assert res.status_code == 404


def test_a_stranger_cannot_delete_someone_elses_report(
    app: FastAPI, client: TestClient, db: Session
) -> None:
    owner = add_user(db)
    authenticate_as(app, owner)
    open_project = add_project(db, owner, instance_visible=True)
    report = create(client, open_project)

    authenticate_as(app, add_user(db))
    assert client.delete(f"/reports/{report['id']}").status_code == 403


# ---------------------------------------------------------------------------
# Append
# ---------------------------------------------------------------------------


def test_append_to_an_empty_report_stores_the_text_as_is(
    client: TestClient, project: Project
) -> None:
    report = create(client, project)

    res = client.post(f"/reports/{report['id']}/append", json={"markdown": "hello"})

    assert res.status_code == 200
    assert res.json()["appended"] is True
    assert res.json()["report"]["markdown"] == "hello"
    assert res.json()["report"]["updated_at"] != report["updated_at"]


def test_append_to_prose_separates_with_one_blank_line(
    client: TestClient, project: Project
) -> None:
    report = create(client, project, markdown="intro\n\n\n")

    res = client.post(f"/reports/{report['id']}/append", json={"markdown": "more"})

    assert res.json()["report"]["markdown"] == "intro\n\nmore"


def test_a_repeated_block_is_not_appended_again(
    client: TestClient, project: Project
) -> None:
    report = create(client, project)
    first = client.post(f"/reports/{report['id']}/append", json={"markdown": "::chart"})
    assert first.json()["appended"] is True

    second = client.post(
        f"/reports/{report['id']}/append", json={"markdown": "\n::chart  \n"}
    )

    assert second.status_code == 200
    assert second.json()["appended"] is False
    assert second.json()["report"]["markdown"] == "::chart"
    assert second.json()["report"]["updated_at"] == first.json()["report"]["updated_at"]


def test_a_viewer_cannot_append(app: FastAPI, client: TestClient, db: Session) -> None:
    owner = add_user(db)
    project = add_project(db, owner)
    authenticate_as(app, owner)
    report = create(client, project, markdown="body")
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)

    authenticate_as(app, viewer)
    res = client.post(f"/reports/{report['id']}/append", json={"markdown": "x"})

    assert res.status_code == 403
    row = db.get(Report, uuid.UUID(report["id"]))
    assert row is not None
    assert row.markdown == "body"


def test_an_append_past_the_text_limit_is_422_and_writes_nothing(
    client: TestClient, db: Session, project: Project
) -> None:
    report = create(client, project, markdown="x" * (REPORT_TEXT_MAX - 1))

    res = client.post(f"/reports/{report['id']}/append", json={"markdown": "yy"})

    assert res.status_code == 422
    db.expire_all()
    row = db.get(Report, uuid.UUID(report["id"]))
    assert row is not None
    assert row.markdown == "x" * (REPORT_TEXT_MAX - 1)
    assert row.updated_at.isoformat() == report["updated_at"].removesuffix("Z")


def test_a_save_with_the_pre_append_token_conflicts(
    client: TestClient, project: Project
) -> None:
    report = create(client, project, markdown="v0")
    appended = client.post(f"/reports/{report['id']}/append", json={"markdown": "v1"})
    assert appended.status_code == 200

    res = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "markdown": "mine"},
    )

    assert res.status_code == 409
    assert res.json()["report"]["markdown"] == "v0\n\nv1"


# ---------------------------------------------------------------------------
# Slug
# ---------------------------------------------------------------------------


def test_same_name_in_one_project_gets_a_numbered_slug(
    client: TestClient, project: Project
) -> None:
    first = create(client, project, name="Scenario notes")
    second = create(client, project, name="Scenario notes")

    assert first["slug"] == "scenario-notes"
    assert second["slug"] == "scenario-notes-2"


def test_same_name_in_another_project_keeps_the_plain_slug(
    client: TestClient, db: Session, project: Project
) -> None:
    create(client, project, name="Scenario notes")
    other = add_project(db, caller(db))

    assert create(client, other, name="Scenario notes")["slug"] == "scenario-notes"


def test_a_rename_keeps_the_slug(client: TestClient, project: Project) -> None:
    report = create(client, project, name="Scenario notes")

    res = client.put(
        f"/reports/{report['id']}",
        json={"updated_at": report["updated_at"], "name": "Something else"},
    )

    assert res.status_code == 200, res.text
    assert res.json()["name"] == "Something else"
    assert res.json()["slug"] == "scenario-notes"


def test_the_list_and_project_contents_carry_the_slug(
    client: TestClient, db: Session, project: Project
) -> None:
    create(client, project, name="Scenario notes")

    listed = client.get("/reports/").json()
    contents = project_contents_response(db, project, caller(db))

    assert [r["slug"] for r in listed] == ["scenario-notes"]
    assert [r.slug for r in contents.reports] == ["scenario-notes"]


def test_a_punctuation_only_name_slugs_to_report(
    client: TestClient, project: Project
) -> None:
    assert create(client, project, name="!!! ???")["slug"] == "report"


def test_resolve_report_finds_by_slug_and_lists_candidates_when_missing(
    client: TestClient, db: Session, project: Project
) -> None:
    created = create(client, project, name="Scenario notes")
    create(client, project, name="Other")
    access = editor_access(project)

    found = report_service.resolve_report(db, access, "scenario-notes")
    assert str(found.id) == created["id"]

    with pytest.raises(report_service.ReportNotFoundError) as exc:
        report_service.resolve_report(db, access, "nope")
    assert [c["slug"] for c in exc.value.extras()["candidates"]] == [
        "other",
        "scenario-notes",
    ]
    assert "scenario-notes" in str(exc.value)
    assert [r.slug for r in report_service.project_reports(db, access)] == [
        "other",
        "scenario-notes",
    ]


@pytest.mark.parametrize("markdown", ["", "  \n "])
def test_a_blank_append_is_rejected(
    client: TestClient, project: Project, markdown: str
) -> None:
    report = create(client, project, markdown="text")

    res = client.post(f"/reports/{report['id']}/append", json={"markdown": markdown})

    assert res.status_code == 422
