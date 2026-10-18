"""The check_artifacts tool, a read-only self-check over the session's artifacts.

Thin wrapper over the artifacts check service. Visibility is gated on a study
being active, same as the artifact and bundle tools.
"""

import pytest
from pydantic_ai.models.test import TestModel

from pypsa_app.backend.agent import check_tools, tools
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import create_session_dir
from pypsa_app.backend.schemas.agent import AgentArtifactCheckResponse
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.agent import artifacts
from tests.helpers.agent import deps_for
from tests.helpers.agent_monitors import add_session
from tests.helpers.agent_services import stub_service

PASSING = AgentArtifactCheckResponse.model_validate(
    {
        "stage": "scoping",
        "run_prefix": None,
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
        "run_prefix": None,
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


# --- visibility gate --------------------------------------------------------


async def _tool_names(deps: TurnDeps) -> set[str]:
    model = TestModel(call_tools=[], custom_output_text="ok")
    await tools.agent.run("hi", deps=deps, model=model)
    return {t.name for t in model.last_model_request_parameters.function_tools}


async def test_check_artifacts_exposed_when_study_active(deps: TurnDeps) -> None:
    assert "check_artifacts" in await _tool_names(deps)


async def test_check_artifacts_hidden_without_study_skill(deps: TurnDeps) -> None:
    deps.skills = set()

    names = await _tool_names(deps)

    assert "check_artifacts" not in names
    assert {"list_networks", "save_report"} <= names


# --- check_artifacts_impl -----------------------------------------------------


async def test_check_artifacts_runs_the_check_at_the_sessions_stage(
    deps: TurnDeps,
) -> None:
    result = await check_tools.check_artifacts_impl(deps)

    assert result["stage"] == "scoping"
    assert result["specs"]["checker"] == "specs"
    assert result["fix"] == [
        f"[FAIL] {f['code']}: {f['msg']}"
        for f in result["specs"]["findings"]
        if f["level"] == "fail"
    ]


async def test_check_artifacts_returns_the_services_verdict(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = stub_service(monkeypatch, artifacts, "check_artifacts", returns=PASSING)

    result = await check_tools.check_artifacts_impl(deps)

    assert seen.called
    assert result["passed"] is True


async def test_check_artifacts_result_carries_fix_lines_from_the_specs_verdict(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, artifacts, "check_artifacts", returns=FAILING)

    result = await check_tools.check_artifacts_impl(deps)

    assert result["fix"] == [
        "[FAIL] key-missing: 'question' is not settled",
    ]


async def test_check_artifacts_fix_is_empty_when_nothing_fails(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, artifacts, "check_artifacts", returns=PASSING)

    result = await check_tools.check_artifacts_impl(deps)

    assert result["fix"] == []


async def test_check_artifacts_surfaces_a_service_failure(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        artifacts,
        "check_artifacts",
        raises=DomainError("internal error", status_code=500),
    )

    result = await check_tools.check_artifacts_impl(deps)

    assert result == {"error": "check_artifacts failed: internal error"}
