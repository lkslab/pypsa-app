"""The bundle tool: submit_bundle.

A thin wrapper over the bundle submit back-channel (task 5). Visibility is
gated on the session having a project, same as the artifact and baseline
tools. When the turn also carries a knowledge config, the call fetches the
knowledge checkout first, since the gate resolves the bundle's cited carrier cards
off the shared volume.
"""

import json
from pathlib import Path

import httpx
import pytest
import respx
from pydantic_ai import ModelRetry

from agent import bundle_tools, knowledge_tools, tools
from agent.deps import TurnDeps
from agent.schemas import KnowledgeConfig, ProjectDirInfo
from tests.helpers.agent import tool_names

BUNDLE_SUBMIT_BACKCHANNEL = "http://app:8000/api/v1/agent/bundle/submit"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"
FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"

RUN_ID = "8a3a2e6e-0000-0000-0000-000000000000"

SUCCESS_BODY = {
    "run_id": RUN_ID,
    "name": "bundle-run-1",
    "status": "queued",
    "model": "pypsa-eur",
    "variant": "config.yaml",
    "configfile": ".pypsa-app/sessions/s1/runs/1/config.yaml",
    "targets": ["results/networks/base_s.nc"],
    "manifest_path": ".pypsa-app/sessions/s1/runs/1/manifest.json",
}


@pytest.fixture
def project() -> ProjectDirInfo:
    return ProjectDirInfo(
        project_id=PROJECT_ID,
        workflow_url="http://repo",
        workdir=f"/nonexistent/projects/{PROJECT_ID}",
        stage="pre-bundle",
    )


@pytest.fixture
async def deps(project: ProjectDirInfo):
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            project=project,
        )


# --- visibility gate --------------------------------------------------------


async def test_submit_bundle_exposed_with_a_project(deps: TurnDeps) -> None:
    assert "submit_bundle" in await tool_names(deps)


async def test_submit_bundle_hidden_at_scoping(deps: TurnDeps) -> None:
    assert deps.project is not None
    deps.project.stage = "scoping"

    assert "submit_bundle" not in await tool_names(deps)


async def test_submit_bundle_hidden_without_a_project(deps: TurnDeps) -> None:
    deps.project = None

    names = await tool_names(deps)

    assert "submit_bundle" not in names
    assert {"list_networks", "save_report"} <= names


# --- submit_bundle_impl -------------------------------------------------------


@respx.mock
async def test_submit_bundle_posts_empty_body_and_returns_json(
    deps: TurnDeps,
) -> None:
    route = respx.post(BUNDLE_SUBMIT_BACKCHANNEL).mock(
        return_value=httpx.Response(201, json=SUCCESS_BODY)
    )

    result = await bundle_tools.submit_bundle_impl(deps)

    assert route.called
    assert json.loads(route.calls[0].request.content) == {}
    assert result == SUCCESS_BODY


@respx.mock
async def test_submit_bundle_422_raises_model_retry_with_detail(
    deps: TurnDeps,
) -> None:
    respx.post(BUNDLE_SUBMIT_BACKCHANNEL).mock(
        return_value=httpx.Response(
            422, json={"detail": "bundle.yaml: [FAIL] kind-not-executable"}
        )
    )

    with pytest.raises(ModelRetry, match="kind-not-executable"):
        await bundle_tools.submit_bundle_impl(deps)


@respx.mock
async def test_submit_bundle_surfaces_500_as_error(deps: TurnDeps) -> None:
    respx.post(BUNDLE_SUBMIT_BACKCHANNEL).mock(
        return_value=httpx.Response(500, json={"detail": "internal error"})
    )

    result = await bundle_tools.submit_bundle_impl(deps)

    assert result == {"error": "internal error"}


@respx.mock
async def test_submit_bundle_surfaces_transport_error(deps: TurnDeps) -> None:
    respx.post(BUNDLE_SUBMIT_BACKCHANNEL).mock(side_effect=httpx.ConnectError("boom"))

    result = await bundle_tools.submit_bundle_impl(deps)

    assert "error" in result


# --- knowledge root is fetched first ------------------------------------------


@respx.mock
async def test_submit_bundle_fetches_knowledge_root_first(
    project: ProjectDirInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gate resolves cited carrier cards off the shared volume, so it must exist."""
    monkeypatch.setattr(knowledge_tools, "_ready", {str(FIXTURE_ROOT)})
    respx.post(BUNDLE_SUBMIT_BACKCHANNEL).mock(
        return_value=httpx.Response(201, json=SUCCESS_BODY)
    )
    calls: list[str] = []
    real_ensure_root = knowledge_tools.ensure_root

    async def spy(deps: TurnDeps) -> Path:
        calls.append("called")
        return await real_ensure_root(deps)

    monkeypatch.setattr(bundle_tools, "ensure_root", spy)

    async with httpx.AsyncClient() as http:
        deps = TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            project=project,
            knowledge=KnowledgeConfig(root=str(FIXTURE_ROOT)),
        )
        await bundle_tools.submit_bundle_impl(deps)

    assert calls == ["called"]


@respx.mock
async def test_submit_bundle_skips_knowledge_root_without_a_config(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No knowledge config on the turn means no checkout to fetch."""
    respx.post(BUNDLE_SUBMIT_BACKCHANNEL).mock(
        return_value=httpx.Response(201, json=SUCCESS_BODY)
    )

    async def boom(_: TurnDeps) -> Path:
        msg = "should not be called"
        raise AssertionError(msg)

    monkeypatch.setattr(bundle_tools, "ensure_root", boom)

    assert deps.knowledge is None
    await bundle_tools.submit_bundle_impl(deps)


# --- instructions ------------------------------------------------------------


@respx.mock
async def test_bundle_instructions_reach_the_model(project: ProjectDirInfo) -> None:
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    from agent.loop import turn_events
    from agent.schemas import AppConfig, ModelConfig, TurnRequest

    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = TurnRequest(
        session_id="s1",
        prompt="submit the bundle",
        model=ModelConfig(
            model="claude-sonnet-4-5",
            api_key="k",
            base_url="https://api.anthropic.com/v1/",
        ),
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
        project=project,
    )
    with tools.agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(request)]

    assert received
    instructions = received[0][-1].instructions or ""
    # The fixture project sits at pre-bundle, whose block names the submit.
    assert "Stage: pre-bundle." in instructions
    assert "submit_bundle" in instructions
