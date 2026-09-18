"""The check_tracker tool, a read-only self-check over the artifact back-channel.

Thin wrapper over the artifacts/check route. Visibility is gated on a study
being active, same as the artifact and bundle tools.
"""

import httpx
import pytest
import respx
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from agent import check_tools, tools
from agent.deps import TurnDeps
from agent.schemas import ProjectDirInfo

CHECK_BACKCHANNEL = "http://app:8000/api/v1/agent/artifacts/check"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"

PASSING_BODY = {
    "stage": "scoping",
    "run_prefixes": [],
    "report": {
        "checker": "report",
        "findings": [{"level": "pass", "code": "title", "msg": "ok"}],
    },
    "tracker": {
        "checker": "tracker",
        "findings": [{"level": "pass", "code": "ok", "msg": "fine"}],
    },
    "passed": True,
}

FAILING_BODY = {
    "stage": "pre-bundle",
    "run_prefixes": [],
    "report": {
        "checker": "report",
        "findings": [
            {
                "level": "fail",
                "code": "prose-missing",
                "msg": "problem statement empty",
            },
        ],
    },
    "tracker": {
        "checker": "tracker",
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


@pytest.fixture
def project() -> ProjectDirInfo:
    return ProjectDirInfo(
        project_id=PROJECT_ID,
        workflow_url="http://repo",
        workdir=f"/nonexistent/projects/{PROJECT_ID}",
    )


@pytest.fixture
async def deps(project: ProjectDirInfo):
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            project=project,
            active_skill="study",
        )


# --- visibility gate --------------------------------------------------------


async def _tool_names(deps: TurnDeps) -> set[str]:
    model = TestModel(call_tools=[], custom_output_text="ok")
    await tools.agent.run("hi", deps=deps, model=model)
    return {t.name for t in model.last_model_request_parameters.function_tools}


async def test_check_tracker_exposed_with_a_project(deps: TurnDeps) -> None:
    assert "check_tracker" in await _tool_names(deps)


async def test_check_tracker_hidden_without_a_project(deps: TurnDeps) -> None:
    deps.project = None

    names = await _tool_names(deps)

    assert "check_tracker" not in names
    assert {"list_networks", "save_report"} <= names


# --- check_artifacts_impl -----------------------------------------------------


@respx.mock
async def test_check_artifacts_passes_stage_as_a_query_param(deps: TurnDeps) -> None:
    route = respx.get(CHECK_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json=PASSING_BODY)
    )

    result = await check_tools.check_artifacts_impl(deps, "scoping")

    assert route.called
    assert route.calls[0].request.url.params["stage"] == "scoping"
    assert result["stage"] == "scoping"
    assert result["passed"] is True


@respx.mock
async def test_check_tracker_defaults_to_the_projects_stage(deps: TurnDeps) -> None:
    route = respx.get(CHECK_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json=PASSING_BODY | {"stage": "pre-bundle"})
    )
    assert deps.project is not None
    deps.project.stage = "pre-bundle"

    def model_fn(messages, info: AgentInfo) -> ModelResponse:
        if len(messages) == 1:
            return ModelResponse(
                parts=[ToolCallPart(tool_name="check_tracker", args={})]
            )
        return ModelResponse(parts=[TextPart(content="checked")])

    with tools.agent.override(model=FunctionModel(model_fn)):
        await tools.agent.run("check", deps=deps)

    assert route.calls[0].request.url.params["stage"] == "pre-bundle"


@respx.mock
async def test_check_artifacts_result_carries_fix_lines_from_both_verdicts(
    deps: TurnDeps,
) -> None:
    respx.get(CHECK_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json=FAILING_BODY)
    )

    result = await check_tools.check_artifacts_impl(deps, "pre-bundle")

    assert result["fix"] == [
        "[FAIL] prose-missing: problem statement empty",
        "[FAIL] key-missing: 'question' is not settled",
    ]


@respx.mock
async def test_check_tracker_hands_the_consultant_the_tracker_verdict_alone(
    deps: TurnDeps,
) -> None:
    """report.md findings are the report writer's, not the consultant's to fix."""
    respx.get(CHECK_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json=FAILING_BODY)
    )

    result = await check_tools.check_tracker_impl(deps, "pre-bundle")

    assert set(result) == {"stage", "tracker", "fix"}
    assert result["tracker"] == FAILING_BODY["tracker"]
    assert result["fix"] == ["[FAIL] key-missing: 'question' is not settled"]


@respx.mock
async def test_check_tracker_passes_a_back_channel_error_through(
    deps: TurnDeps,
) -> None:
    respx.get(CHECK_BACKCHANNEL).mock(
        return_value=httpx.Response(409, json={"detail": "Session has no project"})
    )

    result = await check_tools.check_tracker_impl(deps, "scoping")

    assert result == {"error": "Session has no project"}


@respx.mock
async def test_check_artifacts_fix_is_empty_when_nothing_fails(deps: TurnDeps) -> None:
    respx.get(CHECK_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json=PASSING_BODY)
    )

    result = await check_tools.check_artifacts_impl(deps, "scoping")

    assert result["fix"] == []


@respx.mock
async def test_check_artifacts_surfaces_409_as_error(deps: TurnDeps) -> None:
    respx.get(CHECK_BACKCHANNEL).mock(
        return_value=httpx.Response(409, json={"detail": "Session has no project"})
    )

    result = await check_tools.check_artifacts_impl(deps, "scoping")

    assert result == {"error": "Session has no project"}


@respx.mock
async def test_check_artifacts_surfaces_transport_error(deps: TurnDeps) -> None:
    respx.get(CHECK_BACKCHANNEL).mock(side_effect=httpx.ConnectError("boom"))

    result = await check_tools.check_artifacts_impl(deps, "scoping")

    assert "error" in result


async def test_check_tracker_hidden_without_active_skill(deps: TurnDeps) -> None:
    deps.active_skill = None

    assert "check_tracker" not in await _tool_names(deps)
