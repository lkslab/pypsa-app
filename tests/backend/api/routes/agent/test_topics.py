"""The topics read route that feeds the new-chat hero tiles."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.models import ProjectRole
from tests.backend.api.routes.agent.helpers import (
    AGENT_PREFIX,
    _add_project,
    _caller,
    add_user,
)
from tests.support.knowledge import FIXTURE_TREE
from tests.support.settings import settings_override
from tests.support.users import add_member, authenticate_as

URL = f"{AGENT_PREFIX}/topics"


def _ids(response) -> list[str]:
    assert response.status_code == 200
    return [row["id"] for row in response.json()]


def test_a_project_lists_the_topics_its_model_covers(
    agent_client: TestClient, db: Session
) -> None:
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_workflow="alpha")
    project = _add_project(db, _caller(db))

    r = agent_client.get(URL, params={"project_id": str(project.id)})

    assert _ids(r) == ["alpha"]
    assert set(r.json()[0]) == {"id", "title", "question"}


def test_a_projects_own_workflow_picks_the_topics(
    agent_client: TestClient, db: Session
) -> None:
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_workflow="alpha")
    project = _add_project(db, _caller(db))
    # An uncurated workflow carries no knowledge model, so the default's topics
    # must not leak in.
    project.workflow_url = "https://github.com/lkslab/pypsa-earth"
    db.commit()

    r = agent_client.get(URL, params={"project_id": str(project.id)})

    assert _ids(r) == []


def test_a_viewer_lists_the_projects_topics(
    agent_client: TestClient, app: FastAPI, db: Session
) -> None:
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_workflow="alpha")
    project = _add_project(db, _caller(db))
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    authenticate_as(app, viewer)

    r = agent_client.get(URL, params={"project_id": str(project.id)})

    assert _ids(r) == ["alpha"]


def test_no_project_lists_the_default_models_topics(agent_client: TestClient) -> None:
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_workflow="alpha")

    assert _ids(agent_client.get(URL)) == ["alpha"]


def test_a_tree_with_no_topics_answers_empty(
    agent_client: TestClient, tmp_path: Path
) -> None:
    (tmp_path / "general" / "topics").mkdir(parents=True)
    (tmp_path / "models").mkdir()
    settings_override(
        knowledge_dir=str(tmp_path), default_workflow="https://example.org/w.git"
    )

    assert agent_client.get(URL).json() == []


def test_a_strangers_project_is_404(
    agent_client: TestClient, app: FastAPI, db: Session
) -> None:
    project = _add_project(db, _caller(db))
    authenticate_as(app, add_user(db))

    r = agent_client.get(URL, params={"project_id": str(project.id)})

    assert r.status_code == 404
