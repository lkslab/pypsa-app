"""The Project report: one per project, made on first use, appended to by
the Results board, read through its own route (lkslab/pypsa-app#495)."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.boards import router
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.kernel.workdir import read_report_file
from pypsa_app.backend.models import ProjectRole, Report, User
from pypsa_app.backend.services.reports.project_report import (
    PROJECT_REPORT_NAME,
    ensure_project_report,
    project_report,
)
from pypsa_app.backend.services.reports.report import (
    append_report,
    create_report,
    delete_report,
)
from tests.helpers.users import add_member, add_project, add_user, authenticate_as

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


@pytest.fixture
def app(app_factory) -> FastAPI:  # type: ignore[no-untyped-def]
    return app_factory((router, "/projects"), (projects_router, "/projects"))


@pytest.fixture
def owner(db: Session) -> User:
    return add_user(db)


@pytest.fixture
def project(db: Session, owner: User) -> Project:
    return add_project(db, owner)


def test_ensure_makes_one_report_and_then_returns_it(
    db: Session, project: Project
) -> None:
    assert project_report(db, project) is None
    first, created = ensure_project_report(db, project)
    assert created
    assert first.name == PROJECT_REPORT_NAME
    assert first.project_report
    assert read_report_file(project, first.id) == ""

    again, created = ensure_project_report(db, project)
    assert not created
    assert again.id == first.id
    db.refresh(project)
    assert project.report_id == first.id


def test_old_findings_rows_are_plain_reports(db: Session, project: Project) -> None:
    findings = create_report(db, project, "Findings", "## old\n")
    report, created = ensure_project_report(db, project)
    assert created
    assert report.id != findings.id
    assert db.get(Report, findings.id) is not None
    assert project_report(db, project) is not None


def test_a_deleted_report_is_made_afresh(db: Session, project: Project) -> None:
    first, _ = ensure_project_report(db, project)
    delete_report(db, first)
    db.expire_all()
    assert project_report(db, project) is None
    second, created = ensure_project_report(db, project)
    assert created
    assert second.id != first.id


def test_append_separates_blocks_with_a_blank_line(
    db: Session, project: Project
) -> None:
    report, _ = ensure_project_report(db, project)
    append_report(db, report, "### One\n\nfirst")
    assert read_report_file(project, report.id) == "### One\n\nfirst"
    append_report(db, report, "### Two\n\nsecond\n")
    assert read_report_file(project, report.id) == (
        "### One\n\nfirst\n\n### Two\n\nsecond\n"
    )


def test_the_route_makes_the_report_lazily_and_a_viewer_may_read_it(
    app: FastAPI, db: Session, project: Project
) -> None:
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)
    client = TestClient(app)

    before = client.get(f"/projects/{project.id}")
    assert before.status_code == 200, before.text
    assert before.json()["report_id"] is None

    r = client.get(f"/projects/{project.id}/report")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == PROJECT_REPORT_NAME
    assert body["markdown"] == ""
    assert body["project_id"] == str(project.id)

    again = client.get(f"/projects/{project.id}/report")
    assert again.json()["id"] == body["id"]
    assert db.get(Report, uuid.UUID(body["id"])) is not None

    after = client.get(f"/projects/{project.id}")
    assert after.json()["report_id"] == body["id"]


def test_a_stranger_gets_404(app: FastAPI, db: Session, project: Project) -> None:
    stranger = add_user(db)
    authenticate_as(app, stranger)
    r = TestClient(app).get(f"/projects/{project.id}/report")
    assert r.status_code == 404
