"""Baseline tools: list_baseline_variants, ensure_baseline, get_baseline.

Thin wrappers over the baseline back-channel (task 3). Visibility is gated on
the session having a project, same as the artifact tools. When the turn also
carries a knowledge config, every call fetches the knowledge checkout first,
since the backend reads the model's config variants off the shared volume.
"""

import json
from pathlib import Path

import httpx
import pytest
import respx
from pydantic_ai import ModelRetry

from agent import baseline_tools, knowledge_tools, tools
from agent.deps import TurnDeps
from agent.schemas import KnowledgeConfig, ProjectDirInfo
from tests.helpers.agent import tool_names

BASELINE_BACKCHANNEL = "http://app:8000/api/v1/agent/baseline"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"
FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"

BASELINE_TOOLS = {"list_baseline_variants", "ensure_baseline", "get_baseline"}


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


async def test_baseline_tools_exposed_with_a_project(deps: TurnDeps) -> None:
    assert BASELINE_TOOLS <= await tool_names(deps)


async def test_only_the_variant_listing_shows_at_scoping(deps: TurnDeps) -> None:
    """resolution_variant is settled during scoping; the runs come later."""
    assert deps.project is not None
    deps.project.stage = "scoping"

    names = await tool_names(deps)

    assert "list_baseline_variants" in names
    assert {"ensure_baseline", "get_baseline"}.isdisjoint(names)


async def test_baseline_tools_hidden_without_a_project(deps: TurnDeps) -> None:
    deps.project = None

    names = await tool_names(deps)

    assert names & BASELINE_TOOLS == set()
    assert {"list_networks", "save_report"} <= names


# --- list_baseline_variants --------------------------------------------------


@respx.mock
async def test_list_baseline_variants_returns_route_json(deps: TurnDeps) -> None:
    route = respx.get(f"{BASELINE_BACKCHANNEL}/variants").mock(
        return_value=httpx.Response(
            200, json={"model": "pypsa-eur", "variants": ["config.yaml", "alt.yaml"]}
        )
    )

    result = await baseline_tools.list_baseline_variants_impl(deps, "pypsa-eur")

    assert route.called
    assert route.calls[0].request.url.params["model"] == "pypsa-eur"
    assert result == {"model": "pypsa-eur", "variants": ["config.yaml", "alt.yaml"]}


@respx.mock
async def test_list_baseline_variants_422_raises_model_retry(deps: TurnDeps) -> None:
    respx.get(f"{BASELINE_BACKCHANNEL}/variants").mock(
        return_value=httpx.Response(422, json={"detail": "unknown model"})
    )

    with pytest.raises(ModelRetry, match="unknown model"):
        await baseline_tools.list_baseline_variants_impl(deps, "pypsa-eur")


# --- ensure_baseline ----------------------------------------------------------


@respx.mock
async def test_ensure_baseline_posts_model_and_variant_and_returns_json(
    deps: TurnDeps,
) -> None:
    run_id = "8a3a2e6e-0000-0000-0000-000000000000"
    route = respx.post(BASELINE_BACKCHANNEL).mock(
        return_value=httpx.Response(
            201,
            json={
                "run_id": run_id,
                "status": "queued",
                "variant": "config.yaml",
                "solved_path": "results/networks/base.nc",
                "ready": False,
                "created": True,
            },
        )
    )

    result = await baseline_tools.ensure_baseline_impl(deps, "pypsa-eur", "config.yaml")

    assert route.called
    body = json.loads(route.calls[0].request.content)
    assert body == {"model": "pypsa-eur", "variant": "config.yaml"}
    assert result["run_id"] == run_id
    assert result["created"] is True


@respx.mock
async def test_ensure_baseline_422_raises_model_retry_with_detail(
    deps: TurnDeps,
) -> None:
    respx.post(BASELINE_BACKCHANNEL).mock(
        return_value=httpx.Response(422, json={"detail": "no such variant: nope"})
    )

    with pytest.raises(ModelRetry, match="no such variant: nope"):
        await baseline_tools.ensure_baseline_impl(deps, "pypsa-eur", "nope")


@respx.mock
async def test_ensure_baseline_surfaces_500_as_error(deps: TurnDeps) -> None:
    respx.post(BASELINE_BACKCHANNEL).mock(
        return_value=httpx.Response(500, json={"detail": "internal error"})
    )

    result = await baseline_tools.ensure_baseline_impl(deps, "pypsa-eur", "config.yaml")

    assert result == {"error": "internal error"}


@respx.mock
async def test_ensure_baseline_surfaces_transport_error(deps: TurnDeps) -> None:
    respx.post(BASELINE_BACKCHANNEL).mock(side_effect=httpx.ConnectError("boom"))

    result = await baseline_tools.ensure_baseline_impl(deps, "pypsa-eur", "config.yaml")

    assert "error" in result


# --- get_baseline --------------------------------------------------------------


@respx.mock
async def test_get_baseline_returns_route_json(deps: TurnDeps) -> None:
    respx.get(BASELINE_BACKCHANNEL).mock(
        return_value=httpx.Response(
            200,
            json={
                "run_id": "8a3a2e6e-0000-0000-0000-000000000000",
                "status": "success",
                "variant": "config.yaml",
                "solved_path": "results/networks/base.nc",
                "ready": True,
                "created": False,
            },
        )
    )

    result = await baseline_tools.get_baseline_impl(deps, "pypsa-eur", "config.yaml")

    assert result["ready"] is True
    assert result["status"] == "success"


@respx.mock
async def test_get_baseline_404_maps_to_absent_dict(deps: TurnDeps) -> None:
    respx.get(BASELINE_BACKCHANNEL).mock(
        return_value=httpx.Response(404, json={"detail": "No baseline run"})
    )

    result = await baseline_tools.get_baseline_impl(deps, "pypsa-eur", "config.yaml")

    assert result == {"ready": False, "status": "absent"}


@respx.mock
async def test_get_baseline_422_raises_model_retry(deps: TurnDeps) -> None:
    respx.get(BASELINE_BACKCHANNEL).mock(
        return_value=httpx.Response(422, json={"detail": "overlay missing"})
    )

    with pytest.raises(ModelRetry, match="overlay missing"):
        await baseline_tools.get_baseline_impl(deps, "pypsa-eur", "config.yaml")


# --- knowledge root is fetched first ------------------------------------------


@respx.mock
async def test_ensure_baseline_fetches_knowledge_root_first(
    project: ProjectDirInfo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The backend reads variants off the shared volume, so the checkout must exist."""
    monkeypatch.setattr(knowledge_tools, "_ready", {str(FIXTURE_ROOT)})
    respx.post(BASELINE_BACKCHANNEL).mock(
        return_value=httpx.Response(
            201,
            json={
                "run_id": "8a3a2e6e-0000-0000-0000-000000000000",
                "status": "queued",
                "variant": "config.yaml",
                "solved_path": "results/networks/base.nc",
                "ready": False,
                "created": True,
            },
        )
    )
    calls: list[str] = []
    real_ensure_root = knowledge_tools.ensure_root

    async def spy(deps: TurnDeps) -> Path:
        calls.append("called")
        return await real_ensure_root(deps)

    monkeypatch.setattr(baseline_tools, "ensure_root", spy)

    async with httpx.AsyncClient() as http:
        deps = TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            project=project,
            knowledge=KnowledgeConfig(root=str(FIXTURE_ROOT)),
        )
        await baseline_tools.ensure_baseline_impl(deps, "pypsa-eur", "config.yaml")

    assert calls == ["called"]


@respx.mock
async def test_ensure_baseline_skips_knowledge_root_without_a_config(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No knowledge config on the turn means no checkout to fetch."""
    respx.post(BASELINE_BACKCHANNEL).mock(
        return_value=httpx.Response(
            201,
            json={
                "run_id": "8a3a2e6e-0000-0000-0000-000000000000",
                "status": "queued",
                "variant": "config.yaml",
                "solved_path": "results/networks/base.nc",
                "ready": False,
                "created": True,
            },
        )
    )

    async def boom(_: TurnDeps) -> Path:
        msg = "should not be called"
        raise AssertionError(msg)

    monkeypatch.setattr(baseline_tools, "ensure_root", boom)

    assert deps.knowledge is None
    await baseline_tools.ensure_baseline_impl(deps, "pypsa-eur", "config.yaml")


# --- instructions ------------------------------------------------------------


@respx.mock
async def test_baseline_instructions_reach_the_model(
    project: ProjectDirInfo,
) -> None:
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    from agent.loop import turn_events
    from agent.schemas import AppConfig, ModelConfig, TurnRequest

    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = TurnRequest(
        session_id="s1",
        prompt="check the baseline",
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
    assert "ensure_baseline" in instructions
    assert "status quo" in instructions
