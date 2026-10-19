"""Artifact tools: read_artifact, write_artifact, edit_artifact.

Thin wrappers over the artifact services, driven over real session rows and
session directories. Visibility is gated on a study being active, not on exec
being enabled, so artifacts work in server mode with code execution off.
"""

import re

import pytest
from pydantic_ai import ModelRetry
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel
from sqlalchemy.orm import Session

from pypsa_app.backend.agent import artifact_tools, tools
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import create_session_dir, session_dir
from pypsa_app.backend.models import Project, ProjectRole, User
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.agent import artifacts
from runner.percall.models import ExecConfig
from tests.helpers.agent import collect_events, deps_for, make_turn, tool_names
from tests.helpers.agent_monitors import add_session
from tests.helpers.agent_services import stub_service
from tests.helpers.users import add_member, add_user

ARTIFACT_TOOLS = {"read_artifact", "write_artifact", "edit_artifact"}


@pytest.fixture
def env(store_env) -> tuple[Session, User, Project, TurnDeps]:
    db, user, project = store_env
    session = add_session(db, user, project)
    create_session_dir(project, session.id)
    deps = deps_for(
        db,
        user=user,
        project_row=project,
        session=session,
        project=ProjectDirInfo(
            project_id=str(project.id),
            workflow_url="http://repo",
            workdir=f"/nonexistent/projects/{project.id}",
        ),
        skills={"study"},
    )
    return db, user, project, deps


@pytest.fixture
def deps(env: tuple[Session, User, Project, TurnDeps]) -> TurnDeps:
    return env[3]


@pytest.fixture
def project(deps: TurnDeps) -> ProjectDirInfo:
    assert deps.project is not None
    return deps.project


# --- visibility gate --------------------------------------------------------


async def test_artifact_tools_exposed_when_study_active(deps: TurnDeps) -> None:
    assert ARTIFACT_TOOLS <= await tool_names(deps)


async def test_artifact_tools_exposed_without_exec_config(deps: TurnDeps) -> None:
    """The gate is on the skill, not exec_config, so server mode with exec off works."""
    assert deps.exec_config is None

    assert ARTIFACT_TOOLS <= await tool_names(deps)


async def test_the_consultant_writes_the_specs_only(deps: TurnDeps) -> None:
    """bundle.yaml is the Runner's: the write tools' schema refuses it."""
    model = TestModel(call_tools=[], custom_output_text="ok")
    await tools.agent.run("hi", deps=deps, model=model)
    by_name = {t.name: t for t in model.last_model_request_parameters.function_tools}

    for name in ("write_artifact", "edit_artifact"):
        schema = by_name[name].parameters_json_schema["properties"]["name"]
        # A one-value Literal renders as a const, not an enum.
        assert schema.get("const") == "specs.yaml", (name, schema)
        assert "enum" not in schema
    assert (
        "enum"
        not in by_name["read_artifact"].parameters_json_schema["properties"]["name"]
    )


async def test_artifact_tools_hidden_without_a_project(deps: TurnDeps) -> None:
    deps.project = None

    names = await tool_names(deps)

    assert names & ARTIFACT_TOOLS == set()
    assert {"list_networks", "load_skill"} <= names


# --- read --------------------------------------------------------------------


async def test_read_artifact_scaffolds_specs_on_first_read(deps: TurnDeps) -> None:
    content = await artifact_tools.read_artifact_impl(deps, "specs.yaml")

    assert "schema_version" in content
    again = await artifact_tools.read_artifact_impl(deps, "specs.yaml")
    assert again == content


async def test_read_artifact_refusal_returns_the_detail_without_raising(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        artifacts,
        "read_artifact",
        raises=DomainError("workflow not ready", status_code=409),
    )

    result = await artifact_tools.read_artifact_impl(deps, "specs.yaml")

    assert result == "workflow not ready"


async def test_read_artifact_missing_bundle_returns_the_detail_without_raising(
    deps: TurnDeps,
) -> None:
    result = await artifact_tools.read_artifact_impl(deps, "bundle.yaml")

    assert result == "bundle.yaml does not exist yet"


async def test_read_artifact_service_failure_raises_model_retry(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        artifacts,
        "read_artifact",
        raises=DomainError("internal error", status_code=500),
    )

    with pytest.raises(ModelRetry, match=re.escape("internal error")):
        await artifact_tools.read_artifact_impl(deps, "specs.yaml")


async def test_read_artifact_surfaces_an_unexpected_exception_as_retry(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, artifacts, "read_artifact", raises=OSError("boom"))

    with pytest.raises(ModelRetry, match="boom"):
        await artifact_tools.read_artifact_impl(deps, "specs.yaml")


async def test_a_viewer_reads_but_cannot_write(
    env: tuple[Session, User, Project, TurnDeps],
) -> None:
    db, _, project, _ = env
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    session = add_session(db, viewer, project)
    create_session_dir(project, session.id)
    deps = deps_for(db, user=viewer, project_row=project, session=session)

    read = await artifact_tools.read_artifact_impl(deps, "specs.yaml")
    written = await artifact_tools.write_artifact_impl(deps, "specs.yaml", "x")

    assert "schema_version" in read
    assert written == {"error": "You need the editor role on this project."}


# --- write -------------------------------------------------------------------


async def test_write_artifact_persists_the_content_and_returns_the_verdict(
    env: tuple[Session, User, Project, TurnDeps],
) -> None:
    _, _, project, deps = env

    result = await artifact_tools.write_artifact_impl(
        deps, "specs.yaml", "phases: []\n"
    )

    assert result["name"] == "specs.yaml"
    assert result["verdict"]["checker"] == "specs"
    assert (session_dir(project, deps.session_id) / "specs.yaml").read_text() == (
        "phases: []\n"
    )


async def test_write_artifact_refusal_returns_the_detail_as_an_error(
    deps: TurnDeps,
) -> None:
    result = await artifact_tools.write_artifact_impl(deps, "nope.yaml", "x")

    assert result == {"error": "unknown artifact: nope.yaml"}


async def test_write_artifact_surfaces_a_service_failure_as_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        artifacts,
        "write_artifact",
        raises=DomainError("internal error", status_code=500),
    )

    result = await artifact_tools.write_artifact_impl(deps, "specs.yaml", "# x")

    assert result == {"error": "write_artifact failed: internal error"}


async def test_write_artifact_surfaces_an_unexpected_exception(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, artifacts, "write_artifact", raises=OSError("boom"))

    result = await artifact_tools.write_artifact_impl(deps, "specs.yaml", "# x")

    assert result == {"error": "write_artifact failed: boom"}


# --- edit --------------------------------------------------------------------


async def test_edit_artifact_replaces_the_snippet_and_returns_the_verdict(
    env: tuple[Session, User, Project, TurnDeps],
) -> None:
    _, _, project, deps = env
    await artifact_tools.write_artifact_impl(deps, "specs.yaml", "keys: a\n")

    result = await artifact_tools.edit_artifact_impl(deps, "specs.yaml", "a", "b")

    assert result["verdict"]["checker"] == "specs"
    assert (session_dir(project, deps.session_id) / "specs.yaml").read_text() == (
        "keys: b\n"
    )


async def test_edit_artifact_refusal_returns_the_detail_as_an_error(
    deps: TurnDeps,
) -> None:
    await artifact_tools.write_artifact_impl(deps, "specs.yaml", "keys: a\n")

    result = await artifact_tools.edit_artifact_impl(deps, "specs.yaml", "missing", "x")

    assert result == {"error": "old_string not found in specs.yaml"}


async def test_edit_artifact_surfaces_a_service_failure_as_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        artifacts,
        "edit_artifact",
        raises=DomainError("internal error", status_code=500),
    )

    result = await artifact_tools.edit_artifact_impl(deps, "specs.yaml", "a", "b")

    assert result == {"error": "edit_artifact failed: internal error"}


# --- instructions ------------------------------------------------------------


def _exec_request(project: ProjectDirInfo):
    return make_turn(
        prompt="update the report",
        skills=["study"],
        exec=ExecConfig(
            python="python3",
            timeout=30,
            output_cap=4096,
            default_repo_url="http://repo",
            dryrun_timeout=300,
            report_run_timeout=600,
        ),
        project=project,
    )


async def test_revised_pypsa_app_sentence_reaches_the_model(
    project: ProjectDirInfo,
) -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with tools.agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(_exec_request(project))

    assert received
    instructions = received[0][-1].instructions or ""
    assert "artifact tools" in instructions
    assert "off limits" in instructions


async def test_artifact_instructions_reach_the_model_without_exec(
    project: ProjectDirInfo,
) -> None:
    """Artifact discipline reaches the model even with exec off (server mode)."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = make_turn(prompt="update the report", skills=["study"], project=project)
    with tools.agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(request)

    assert received
    instructions = received[0][-1].instructions or ""
    assert "read_artifact" in instructions
    assert "[FAIL]" in instructions


async def test_artifact_tools_hidden_without_the_study_skill(deps: TurnDeps) -> None:
    """Light mode: a project alone does not expose the study's artifact tools."""
    deps.skills = frozenset()

    names = await tool_names(deps)

    assert names & ARTIFACT_TOOLS == set()
    assert "list_networks" in names
