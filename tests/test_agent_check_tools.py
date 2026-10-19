"""The check_specs tool, a read-only self-check over the session's artifacts.

Thin wrapper over the artifacts check service. Visibility is gated on a study
being active and a project, same as the artifact and bundle tools.
"""

import pytest
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pypsa_app.backend.agent import check_tools, tools
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import create_session_dir
from pypsa_app.backend.schemas.agent import AgentArtifactCheckResponse
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from tests.helpers.agent import deps_for, tool_names
from tests.helpers.agent_monitors import add_session
from tests.helpers.agent_services import stub_service

PASSING = AgentArtifactCheckResponse.model_validate(
    {
        "stage": "scoping",
        "run_prefixes": [],
        "specs": {
            "checker": "specs",
            "findings": [{"level": "pass", "code": "ok", "msg": "fine"}],
        },
        "passed": True,
    }
)

FAILING = AgentArtifactCheckResponse.model_validate(
    {
        "stage": "pre-bundle",
        "run_prefixes": [],
        "specs": {
            "checker": "specs",
            "findings": [
                {
                    "level": "fail",
                    "code": "key-missing",
                    "msg": "'question' is not settled",
                },
            ],
        },
        "passed": False,
    }
)


@pytest.fixture
def env(store_env):
    db, user, project = store_env
    session = add_session(db, user, project)
    create_session_dir(project, session.id)
    return db, user, project, session


@pytest.fixture
def deps(env) -> TurnDeps:
    db, user, project, session = env
    return deps_for(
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


def _stage_of(stub) -> str:
    """The stage the stubbed `artifact_check(db, session, stage)` was called at."""
    return stub.args[2]


# --- visibility gate --------------------------------------------------------


async def test_check_specs_exposed_with_a_project(deps: TurnDeps) -> None:
    assert "check_specs" in await tool_names(deps)


async def test_check_specs_hidden_without_a_project(deps: TurnDeps) -> None:
    deps.project = None

    names = await tool_names(deps)

    assert "check_specs" not in names
    assert {"list_networks", "load_skill"} <= names


async def test_check_specs_hidden_without_the_study_skill(deps: TurnDeps) -> None:
    assert "check_specs" not in await tool_names(deps, skills=set())


# --- check_artifacts_impl -----------------------------------------------------


async def test_check_artifacts_runs_the_check_at_the_given_stage(
    deps: TurnDeps,
) -> None:
    result = await check_tools.check_artifacts_impl(deps, "scoping")

    assert result["stage"] == "scoping"
    assert result["run_prefixes"] == []
    assert result["specs"]["checker"] == "specs"
    assert result["fix"] == [
        f"[FAIL] {f['code']}: {f['msg']}"
        for f in result["specs"]["findings"]
        if f["level"] == "fail"
    ]


async def test_check_artifacts_passes_the_stage_to_the_service(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = stub_service(monkeypatch, check_tools, "artifact_check", returns=PASSING)

    result = await check_tools.check_artifacts_impl(deps, "scoping")

    assert seen.called
    assert _stage_of(seen) == "scoping"
    assert result["stage"] == "scoping"
    assert result["passed"] is True


async def test_check_specs_defaults_to_the_projects_stage(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = stub_service(
        monkeypatch,
        check_tools,
        "artifact_check",
        returns=PASSING.model_copy(update={"stage": "pre-bundle"}),
    )
    assert deps.project is not None
    deps.project.stage = "pre-bundle"

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(parts=[ToolCallPart(tool_name="check_specs", args={})])
        return ModelResponse(parts=[TextPart(content="checked")])

    with tools.agent.override(model=FunctionModel(model_fn)):
        await tools.agent.run("check", deps=deps)

    assert _stage_of(seen) == "pre-bundle"


async def test_check_artifacts_result_carries_fix_lines_from_the_specs_verdict(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, check_tools, "artifact_check", returns=FAILING)

    result = await check_tools.check_artifacts_impl(deps, "pre-bundle")

    assert result["fix"] == ["[FAIL] key-missing: 'question' is not settled"]


async def test_check_specs_hands_the_consultant_the_specs_verdict_alone(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The specs verdict and its own fix list, nothing else."""
    stub_service(monkeypatch, check_tools, "artifact_check", returns=FAILING)

    result = await check_tools.check_specs_impl(deps, "pre-bundle")

    assert set(result) == {"stage", "specs", "fix"}
    assert result["specs"] == FAILING.model_dump(mode="json")["specs"]
    assert result["fix"] == ["[FAIL] key-missing: 'question' is not settled"]


async def test_check_specs_passes_a_refusal_through(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        check_tools,
        "artifact_check",
        raises=DomainError("Session has no project", status_code=409),
    )

    result = await check_tools.check_specs_impl(deps, "scoping")

    assert result == {"error": "Session has no project"}


async def test_check_artifacts_fix_is_empty_when_nothing_fails(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, check_tools, "artifact_check", returns=PASSING)

    result = await check_tools.check_artifacts_impl(deps, "scoping")

    assert result["fix"] == []


async def test_check_artifacts_surfaces_a_service_failure(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        check_tools,
        "artifact_check",
        raises=DomainError("internal error", status_code=500),
    )

    result = await check_tools.check_artifacts_impl(deps, "scoping")

    assert result == {"error": "check_artifacts failed: internal error"}
