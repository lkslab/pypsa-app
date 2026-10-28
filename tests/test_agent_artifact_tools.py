"""Artifact tools: read_artifact, write_artifact, edit_artifact.

Thin wrappers over the artifact services, driven over real session rows and
session directories. Visibility is gated on a study being active, not on exec
being enabled, so artifacts work in server mode with code execution off.
"""

import pytest
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy.orm import Session

from pypsa_app.backend.agent import artifact_tools
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import Project, ProjectRole, User
from pypsa_app.backend.schemas.exec import ExecConfig
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.agent import artifacts
from pypsa_app.backend.workdir.paths import create_session_dir, session_dir
from tests.helpers.agent import collect_events, deps_for, make_turn, tool_names
from tests.helpers.agent_llm import patch_build_model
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


async def test_artifact_tools_hidden_without_study_skill(deps: TurnDeps) -> None:
    deps.skills = set()

    names = await tool_names(deps)

    assert names & ARTIFACT_TOOLS == set()
    assert {"list_networks", "save_report"} <= names


# --- read --------------------------------------------------------------------


async def test_read_artifact_scaffolds_specs_on_first_read(deps: TurnDeps) -> None:
    result = await artifact_tools.read_artifact_impl(deps, "specs.yaml")

    assert result["name"] == "specs.yaml"
    assert "schema_version" in result["content"]
    again = await artifact_tools.read_artifact_impl(deps, "specs.yaml")
    assert again == result


async def test_read_artifact_refusal_returns_the_detail_as_an_error(
    deps: TurnDeps,
) -> None:
    result = await artifact_tools.read_artifact_impl(deps, "bundle.yaml")

    assert result == {"error": "bundle.yaml does not exist yet"}


async def test_read_artifact_surfaces_a_service_failure_as_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        artifacts,
        "read_artifact",
        raises=UnavailableError("internal error"),
    )

    result = await artifact_tools.read_artifact_impl(deps, "specs.yaml")

    assert result == {"error": "read_artifact failed: internal error"}


async def test_read_artifact_surfaces_an_unexpected_exception(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, artifacts, "read_artifact", raises=OSError("boom"))

    result = await artifact_tools.read_artifact_impl(deps, "specs.yaml")

    assert result == {"error": "read_artifact failed: boom"}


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

    assert read["name"] == "specs.yaml"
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
        raises=UnavailableError("internal error"),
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
        raises=UnavailableError("internal error"),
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
    monkeypatch: pytest.MonkeyPatch,
    project: ProjectDirInfo,
) -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(_exec_request(project))

    assert received
    instructions = received[0][-1].instructions or ""
    assert "artifact tools" in instructions
    assert "off limits" in instructions


async def test_artifact_instructions_reach_the_model_without_exec(
    monkeypatch: pytest.MonkeyPatch,
    project: ProjectDirInfo,
) -> None:
    """Artifact discipline reaches the model even with exec off (server mode)."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = make_turn(prompt="update the report", skills=["study"], project=project)
    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(request)

    assert received
    instructions = received[0][-1].instructions or ""
    assert "read_artifact" in instructions
    assert "[FAIL]" in instructions
