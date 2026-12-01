"""The topics read route that feeds the new-chat hero tiles."""

import shutil
from pathlib import Path

from fastapi.testclient import TestClient

from tests.backend.api.routes.agent.helpers import AGENT_PREFIX
from tests.support.knowledge import FIXTURE_TREE
from tests.support.settings import settings_override

URL = f"{AGENT_PREFIX}/topics"


def _ids(response) -> list[str]:
    assert response.status_code == 200
    return [row["id"] for row in response.json()]


def test_the_general_topics_are_listed_without_a_project(
    agent_client: TestClient,
) -> None:
    settings_override(knowledge_dir=str(FIXTURE_TREE), default_model="alpha")

    r = agent_client.get(URL)

    # `beta` is uncovered by the only model, yet a general topic all the same.
    assert _ids(r) == ["alpha", "beta"]
    assert set(r.json()[0]) == {"id", "title", "question"}


def test_a_tree_with_no_topics_answers_empty(
    agent_client: TestClient, tmp_path: Path
) -> None:
    shutil.copytree(FIXTURE_TREE, tmp_path, dirs_exist_ok=True)
    shutil.rmtree(tmp_path / "general" / "topics")
    shutil.rmtree(tmp_path / "models" / "alpha" / "topics", ignore_errors=True)
    (tmp_path / "general" / "topics").mkdir()
    settings_override(knowledge_dir=str(tmp_path), default_model="alpha")

    assert agent_client.get(URL).json() == []
