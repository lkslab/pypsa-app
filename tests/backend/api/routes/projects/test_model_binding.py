"""Project routes: creating a project bound to a registry model, cloning it."""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from knowledge import Registry
from pypsa_app.backend.models import Project
from tests.support.knowledge import FIXTURE_TREE
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user, authenticate_as

ALPHA = Registry.open(FIXTURE_TREE).manifest("alpha").workflow


@pytest.fixture(autouse=True)
def _fixture_registry() -> None:
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_model="alpha")


def _create(app: FastAPI, db: Session, body: dict[str, object]) -> dict[str, object]:
    authenticate_as(app, add_user(db))
    res = TestClient(app).post("/projects/", json=body)
    assert res.status_code == 201, res.text
    return res.json()


def test_create_with_a_registry_id_binds_it(app: FastAPI, db: Session) -> None:
    assert _create(app, db, {"model": "alpha"})["model_id"] == "alpha"


def test_create_without_a_model_binds_the_default_model(
    app: FastAPI, db: Session
) -> None:
    assert _create(app, db, {})["model_id"] == "alpha"


def test_create_with_an_explicit_null_binds_no_model(app: FastAPI, db: Session) -> None:
    assert _create(app, db, {"model": None})["model_id"] is None


def test_create_with_an_unknown_id_is_a_422_listing_the_registry(
    app: FastAPI, db: Session
) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).post("/projects/", json={"model": "nonsense"})

    assert res.status_code == 422, res.text
    assert "alpha" in res.json()["detail"]


def _project(app: FastAPI, db: Session, **fields: object) -> Project:
    owner = add_user(db)
    project = add_project(db, owner)
    for key, value in fields.items():
        setattr(project, key, value)
    db.commit()
    authenticate_as(app, owner)
    return project


def _clone(app: FastAPI, project: Project, body: dict[str, object]):
    return TestClient(app).post(f"/projects/{project.id}/workflow", json=body)


def test_clone_by_id_binds_the_model_and_pins_the_manifest_ref(
    app: FastAPI, db: Session
) -> None:
    project = _project(app, db)

    res = _clone(app, project, {"workflow": "alpha"})

    assert res.status_code == 202, res.text
    db.refresh(project)
    assert project.model_id == "alpha"
    assert project.workflow_url == ALPHA.repository
    assert project.workflow_ref == ALPHA.pinned_ref


def test_clone_by_id_with_a_ref_override(app: FastAPI, db: Session) -> None:
    project = _project(app, db)

    res = _clone(app, project, {"workflow": "alpha", "ref": "deadbeef"})

    assert res.status_code == 202, res.text
    db.refresh(project)
    assert project.model_id == "alpha"
    assert project.workflow_ref == "deadbeef"


def test_clone_by_raw_url_binds_no_model(app: FastAPI, db: Session) -> None:
    project = _project(app, db, model_id="alpha")

    res = _clone(app, project, {"workflow": "https://example.com/w.git", "ref": "main"})

    assert res.status_code == 202, res.text
    db.refresh(project)
    assert project.model_id is None
    assert project.workflow_url == "https://example.com/w.git"
    assert project.workflow_ref == "main"


def test_clone_with_an_empty_body_clones_the_projects_model(
    app: FastAPI, db: Session
) -> None:
    project = _project(app, db, model_id="alpha")

    res = _clone(app, project, {})

    assert res.status_code == 202, res.text
    db.refresh(project)
    assert project.workflow_url == ALPHA.repository
    assert project.workflow_ref == ALPHA.pinned_ref


def test_clone_with_an_empty_body_on_an_unbound_project_takes_the_default(
    app: FastAPI, db: Session
) -> None:
    project = _project(app, db)

    res = _clone(app, project, {})

    assert res.status_code == 202, res.text
    db.refresh(project)
    assert project.model_id == "alpha"


def test_clone_with_an_unknown_id_is_a_422_listing_the_registry(
    app: FastAPI, db: Session
) -> None:
    project = _project(app, db)

    res = _clone(app, project, {"workflow": "nonsense"})

    assert res.status_code == 422, res.text
    assert "alpha" in res.json()["detail"]


def test_a_conflicting_clone_after_binding_is_a_409_naming_the_model(
    app: FastAPI, db: Session
) -> None:
    project = _project(
        app, db, model_id="alpha", workflow_url=ALPHA.repository, workflow_error="x"
    )

    res = _clone(app, project, {"workflow": "https://example.com/other.git"})

    assert res.status_code == 409, res.text
    assert "alpha" in res.json()["detail"]
