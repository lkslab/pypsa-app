"""Artifact tools: read_artifact, write_artifact, edit_artifact.

Thin wrappers over the artifact back-channel (task 5). Visibility is gated
on a study being active, not on exec being enabled, so artifacts work in
server mode with code execution off.
"""

import json
import re

import httpx
import pytest
import respx
from pydantic_ai import ModelRetry
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.models.test import TestModel

from agent import artifact_tools, tools
from agent.deps import TurnDeps
from agent.loop import turn_events
from agent_contract.schemas import (
    AppConfig,
    ModelConfig,
    ProjectDirInfo,
    TurnRequest,
)
from runner.percall.models import ExecConfig
from tests.helpers.agent import tool_names
from tests.helpers.back_channel import refusal

ARTIFACTS_BACKCHANNEL = "http://app:8000/api/v1/agent/artifacts"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"

ARTIFACT_TOOLS = {"read_artifact", "write_artifact", "edit_artifact"}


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
            skills={"study"},
        )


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


@respx.mock
async def test_read_artifact_returns_route_content(deps: TurnDeps) -> None:
    respx.get(f"{ARTIFACTS_BACKCHANNEL}/specs.yaml").mock(
        return_value=httpx.Response(
            200, json={"name": "specs.yaml", "content": "# scaffold"}
        )
    )

    content = await artifact_tools.read_artifact_impl(deps, "specs.yaml")

    assert content == "# scaffold"


@respx.mock
async def test_read_artifact_409_returns_detail_without_raising(
    deps: TurnDeps,
) -> None:
    respx.get(f"{ARTIFACTS_BACKCHANNEL}/specs.yaml").mock(
        return_value=httpx.Response(409, json={"detail": "workflow not ready"})
    )

    result = await artifact_tools.read_artifact_impl(deps, "specs.yaml")

    assert result == "workflow not ready"


@respx.mock
async def test_read_artifact_422_returns_detail_without_raising(
    deps: TurnDeps,
) -> None:
    respx.get(f"{ARTIFACTS_BACKCHANNEL}/bundle.yaml").mock(
        return_value=httpx.Response(
            422, json={"detail": "bundle.yaml does not exist yet"}
        )
    )

    result = await artifact_tools.read_artifact_impl(deps, "bundle.yaml")

    assert result == "bundle.yaml does not exist yet"


@respx.mock
async def test_read_artifact_500_raises_model_retry(deps: TurnDeps) -> None:
    respx.get(f"{ARTIFACTS_BACKCHANNEL}/specs.yaml").mock(
        return_value=httpx.Response(500, json={"detail": "internal error"})
    )

    with pytest.raises(ModelRetry, match=re.escape("internal error")):
        await artifact_tools.read_artifact_impl(deps, "specs.yaml")


@respx.mock
async def test_read_artifact_surfaces_transport_error_as_retry(
    deps: TurnDeps,
) -> None:
    respx.get(f"{ARTIFACTS_BACKCHANNEL}/specs.yaml").mock(
        side_effect=httpx.ConnectError("boom")
    )

    with pytest.raises(ModelRetry):
        await artifact_tools.read_artifact_impl(deps, "specs.yaml")


# --- write -------------------------------------------------------------------


@respx.mock
async def test_write_artifact_posts_content_and_returns_verdict(
    deps: TurnDeps,
) -> None:
    route = respx.put(f"{ARTIFACTS_BACKCHANNEL}/specs.yaml").mock(
        return_value=httpx.Response(
            200,
            json={
                "name": "specs.yaml",
                "verdict": {
                    "checker": "specs",
                    "findings": [{"level": "pass", "code": "ok", "msg": "fine"}],
                },
            },
        )
    )

    result = await artifact_tools.write_artifact_impl(
        deps, "specs.yaml", "phases: []\n"
    )

    assert route.called
    body = json.loads(route.calls[0].request.content)
    assert body == {"content": "phases: []\n"}
    assert result["name"] == "specs.yaml"
    assert result["verdict"]["checker"] == "specs"


@respx.mock
async def test_write_artifact_422_returns_the_detail_as_an_error(
    deps: TurnDeps,
) -> None:
    respx.put(f"{ARTIFACTS_BACKCHANNEL}/specs.yaml").mock(
        return_value=refusal(422, "unknown artifact: nope")
    )

    result = await artifact_tools.write_artifact_impl(deps, "specs.yaml", "x")

    assert result == {"error": "unknown artifact: nope"}


@respx.mock
async def test_write_artifact_surfaces_500_as_error(deps: TurnDeps) -> None:
    respx.put(f"{ARTIFACTS_BACKCHANNEL}/specs.yaml").mock(
        return_value=httpx.Response(500, json={"detail": "internal error"})
    )

    result = await artifact_tools.write_artifact_impl(deps, "specs.yaml", "# x")

    assert result == {"error": "PUT /agent/artifacts/specs.yaml failed: internal error"}


@respx.mock
async def test_write_artifact_surfaces_transport_error(deps: TurnDeps) -> None:
    respx.put(f"{ARTIFACTS_BACKCHANNEL}/specs.yaml").mock(
        side_effect=httpx.ConnectError("boom")
    )

    result = await artifact_tools.write_artifact_impl(deps, "specs.yaml", "# x")

    assert "error" in result


# --- edit --------------------------------------------------------------------


@respx.mock
async def test_edit_artifact_posts_old_and_new_string(deps: TurnDeps) -> None:
    route = respx.post(f"{ARTIFACTS_BACKCHANNEL}/specs.yaml/edit").mock(
        return_value=httpx.Response(
            200,
            json={
                "name": "specs.yaml",
                "verdict": {"checker": "specs", "findings": []},
            },
        )
    )

    result = await artifact_tools.edit_artifact_impl(deps, "specs.yaml", "a", "b")

    assert route.called
    body = json.loads(route.calls[0].request.content)
    assert body == {"old_string": "a", "new_string": "b"}
    assert result["verdict"]["checker"] == "specs"


@respx.mock
async def test_edit_artifact_422_returns_the_detail_as_an_error(
    deps: TurnDeps,
) -> None:
    respx.post(f"{ARTIFACTS_BACKCHANNEL}/specs.yaml/edit").mock(
        return_value=refusal(422, "old_string not found in specs.yaml")
    )

    result = await artifact_tools.edit_artifact_impl(deps, "specs.yaml", "missing", "x")

    assert result == {"error": "old_string not found in specs.yaml"}


@respx.mock
async def test_edit_artifact_surfaces_500_as_error(deps: TurnDeps) -> None:
    respx.post(f"{ARTIFACTS_BACKCHANNEL}/specs.yaml/edit").mock(
        return_value=httpx.Response(500, json={"detail": "internal error"})
    )

    result = await artifact_tools.edit_artifact_impl(deps, "specs.yaml", "a", "b")

    assert result == {
        "error": "POST /agent/artifacts/specs.yaml/edit failed: internal error"
    }


# --- instructions ------------------------------------------------------------


def _exec_request(project: ProjectDirInfo) -> TurnRequest:
    return TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt="update the report",
        skills={"study"},
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5",
                api_key="k",
                base_url="https://api.anthropic.com/v1/",
            )
        },
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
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


@respx.mock
async def test_revised_pypsa_app_sentence_reaches_the_model(
    project: ProjectDirInfo,
) -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    with tools.agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(_exec_request(project))]

    assert received
    instructions = received[0][-1].instructions or ""
    assert "artifact tools" in instructions
    assert "off limits" in instructions


@respx.mock
async def test_artifact_instructions_reach_the_model_without_exec(
    project: ProjectDirInfo,
) -> None:
    """Artifact discipline reaches the model even with exec off (server mode)."""
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt="update the report",
        skills={"study"},
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5",
                api_key="k",
                base_url="https://api.anthropic.com/v1/",
            )
        },
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
        project=project,
    )
    with tools.agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(request)]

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
