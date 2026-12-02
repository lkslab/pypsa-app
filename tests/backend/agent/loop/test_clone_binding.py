"""The rebind window through the `clone_workflow` tool, on the real clone service."""

import json
from pathlib import Path

import pytest
from pydantic_ai.models.function import AgentInfo, DeltaToolCall, FunctionModel

from pypsa_app.backend.models import Project
from pypsa_app.backend.services.agent.turn_sink import ToolResult
from tests.backend.agent.loop.helpers import PROJECT_ID, _request
from tests.support.agent import collect_events, of
from tests.support.agent_llm import patch_build_model
from tests.support.knowledge import two_model_tree
from tests.support.settings import settings_override

ALPHA_GIT = "https://example.org/org/alpha.git"
BETA_GIT = "https://example.org/org/beta.git"


@pytest.fixture(autouse=True)
def _two_models(tmp_path: Path) -> None:
    settings_override(
        knowledge_dir=str(two_model_tree(tmp_path)), default_model="alpha"
    )


def _set_project(engine_db, **fields: object) -> None:
    project = engine_db.get(Project, PROJECT_ID)
    for name, value in fields.items():
        setattr(project, name, value)
    engine_db.commit()


async def _clone(monkeypatch: pytest.MonkeyPatch, args: dict[str, str]) -> ToolResult:
    async def stream_model(messages, info: AgentInfo):
        if len(messages) == 1:
            yield {0: DeltaToolCall(name="clone_workflow", json_args=json.dumps(args))}
        else:
            yield "Done."

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    events = await collect_events(_request("clone it"))
    return of(events, ToolResult)[0]


def _row(engine_db) -> Project:
    engine_db.expire_all()
    project = engine_db.get(Project, PROJECT_ID)
    assert project is not None
    return project


async def test_a_clone_naming_another_model_rebinds_an_uncloned_project(
    monkeypatch: pytest.MonkeyPatch, engine_db
) -> None:
    _set_project(engine_db, model_id="alpha")

    await _clone(monkeypatch, {"model": "beta"})

    project = _row(engine_db)
    assert project.model_id == "beta"
    assert project.workflow_url == BETA_GIT


async def test_a_clone_naming_another_model_on_a_cloned_project_conflicts(
    monkeypatch: pytest.MonkeyPatch, engine_db
) -> None:
    _set_project(
        engine_db, model_id="alpha", workflow_url=ALPHA_GIT, workflow_error="x"
    )

    result = await _clone(monkeypatch, {"model": "beta"})

    project = _row(engine_db)
    assert (project.model_id, project.workflow_url) == ("alpha", ALPHA_GIT)
    assert "bound to model 'alpha'" in result.summary


async def test_a_raw_url_clone_binds_no_model(
    monkeypatch: pytest.MonkeyPatch, engine_db
) -> None:
    _set_project(engine_db, model_id="alpha")

    await _clone(monkeypatch, {"url": "https://example.com/other.git"})

    project = _row(engine_db)
    assert project.model_id is None
    assert project.workflow_url == "https://example.com/other.git"
