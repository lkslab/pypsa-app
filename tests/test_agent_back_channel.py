"""The back-channel helper's one error policy, against respx fakes."""

import httpx
import pytest
import respx

from agent_contract.errors import ErrorCode
from agent_contract.schemas import ArmedMonitor, MonitorContext, ProjectDirInfo
from pypsa_app.backend.agent.back_channel import BackChannelRefusal, back_channel, send
from pypsa_app.backend.agent.deps import TurnDeps
from tests.helpers.back_channel import refusal

BASE_URL = "http://app:8000"
RUNS = f"{BASE_URL}/api/v1/agent/runs"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"
WORKFLOW = f"{BASE_URL}/api/v1/agent/workflow"
WORKFLOW_STATUS = f"{BASE_URL}/api/v1/projects/{PROJECT_ID}/workflow"


@pytest.fixture
async def deps():
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url=BASE_URL,
            turn_token="tok",
            http=http,
            project=ProjectDirInfo(
                project_id=PROJECT_ID, workflow_url="http://repo", workdir="/w"
            ),
        )


@respx.mock
async def test_a_2xx_returns_the_parsed_object_and_sends_the_turn_token(
    deps: TurnDeps,
) -> None:
    route = respx.post(RUNS).mock(return_value=httpx.Response(201, json={"id": "r"}))

    result = await back_channel(deps, "POST", "/agent/runs", json={"a": 1})

    assert result == {"id": "r"}
    assert route.calls.last.request.headers["Authorization"] == "Bearer tok"


@respx.mock
async def test_a_422_returns_the_detail_as_an_error(deps: TurnDeps) -> None:
    respx.post(RUNS).mock(return_value=refusal(422, "configfile is required"))

    result = await back_channel(deps, "POST", "/agent/runs")

    assert result == {"error": "configfile is required"}


@respx.mock
async def test_an_opted_in_422_raises_the_refusal(deps: TurnDeps) -> None:
    respx.post(RUNS).mock(return_value=refusal(422, "configfile is required"))

    with pytest.raises(BackChannelRefusal) as exc_info:
        await back_channel(deps, "POST", "/agent/runs", refusals=True)

    assert exc_info.value.status == 422
    assert exc_info.value.detail == "configfile is required"


@respx.mock
async def test_a_transport_error_returns_an_error_naming_the_call(
    deps: TurnDeps,
) -> None:
    respx.post(RUNS).mock(side_effect=httpx.ConnectError("refused"))

    result = await back_channel(deps, "POST", "/agent/runs")

    assert result == {"error": "POST /agent/runs failed: refused"}


@respx.mock
async def test_a_5xx_returns_an_error_naming_the_call(deps: TurnDeps) -> None:
    respx.post(RUNS).mock(return_value=refusal(500, "boom"))

    result = await back_channel(deps, "POST", "/agent/runs")

    assert result == {"error": "POST /agent/runs failed: boom"}


@respx.mock
async def test_workflow_not_ready_halts_on_the_armed_clone_monitor(
    deps: TurnDeps,
) -> None:
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id="mon-1",
                kind="task",
                subject_id="task-1",
                name="workflow clone",
                started_at="2026-01-01T00:00:00",
            )
        ]
    )
    respx.post(RUNS).mock(return_value=refusal(409, code=ErrorCode.WORKFLOW_NOT_READY))
    respx.get(WORKFLOW_STATUS).mock(
        return_value=httpx.Response(200, json={"status": "cloning"})
    )

    result = await back_channel(deps, "POST", "/agent/runs", refusals=True)

    assert "monitor mon-1" in result["error"]
    assert deps.halt == "monitor mon-1 armed on task workflow clone"


@respx.mock
async def test_an_uncoded_refusal_returns_its_detail(deps: TurnDeps) -> None:
    respx.post(RUNS).mock(return_value=refusal(409, "project directory unavailable"))

    result = await back_channel(deps, "POST", "/agent/runs")

    assert result == {"error": "project directory unavailable"}


@respx.mock
async def test_an_opted_in_refusal_raises_with_status_code_and_detail(
    deps: TurnDeps,
) -> None:
    respx.post(WORKFLOW).mock(
        return_value=refusal(409, "ready", code=ErrorCode.WORKFLOW_READY)
    )

    with pytest.raises(BackChannelRefusal) as exc_info:
        await back_channel(deps, "POST", "/agent/workflow", refusals=True)

    assert exc_info.value.status == 409
    assert exc_info.value.code == ErrorCode.WORKFLOW_READY
    assert exc_info.value.detail == "ready"


@respx.mock
async def test_a_non_json_error_body_falls_back_to_the_response_text(
    deps: TurnDeps,
) -> None:
    respx.get(RUNS).mock(return_value=httpx.Response(404, text="no such route"))

    with pytest.raises(BackChannelRefusal) as exc_info:
        await send(deps, "GET", "/agent/runs")

    assert exc_info.value.detail == "no such route"
    assert exc_info.value.code is None
