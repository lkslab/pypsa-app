"""The bundle tool: submit_bundle.

A thin wrapper over the bundle submit back-channel (task 5). Visibility is
gated on a study being active, same as the artifact tools.
When the turn also carries a knowledge config, the call fetches the
knowledge checkout first, since the gate resolves the bundle's cited cards
off the shared volume.
"""

import json
from pathlib import Path

import httpx
import pytest
import respx

from agent_contract.schemas import ProjectDirInfo
from pypsa_app.backend.agent import bundle_tools, tools
from pypsa_app.backend.agent.deps import TurnDeps
from runner.percall.models import ExecConfig
from tests.helpers.agent import tool_names
from tests.helpers.back_channel import refusal

BUNDLE_SUBMIT_BACKCHANNEL = "http://app:8000/api/v1/agent/bundle/submit"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"
FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"

RUN_ID = "8a3a2e6e-0000-0000-0000-000000000000"

SUCCESS_BODY = {
    "run_id": RUN_ID,
    "name": "bundle-run-1",
    "status": "queued",
    "model": "pypsa-eur",
    "configfile": ".pypsa-app/sessions/s1/runs/1/config.yaml",
    "targets": ["results/networks/base_s.nc"],
    "manifest_path": ".pypsa-app/sessions/s1/runs/1/manifest.json",
    "monitor_id": "mon-1",
}


@pytest.fixture
def project() -> ProjectDirInfo:
    return ProjectDirInfo(
        project_id=PROJECT_ID,
        workflow_url="http://repo",
        workdir=f"/nonexistent/projects/{PROJECT_ID}",
        stage="post-oracle",
    )


@pytest.fixture
def exec_config() -> ExecConfig:
    return ExecConfig(
        python="python3",
        timeout=30,
        output_cap=4096,
        default_repo_url="http://repo",
        dryrun_timeout=300,
        report_run_timeout=600,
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


async def test_submit_bundle_exposed_when_study_active(deps: TurnDeps) -> None:
    assert "submit_bundle" in await tool_names(deps)


async def test_submit_bundle_hidden_without_study_skill(deps: TurnDeps) -> None:
    deps.skills = set()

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
    assert deps.halt == "monitor mon-1 armed on run bundle-run-1"


async def test_submit_bundle_success_hides_every_tool(deps: TurnDeps) -> None:
    """A halted turn hides every tool on the next request, submit_bundle
    included, so the model cannot re-submit in the same turn."""
    deps.halt = "monitor mon-1 armed on run bundle-run-1"

    names = await tool_names(deps)

    assert names == set()


@respx.mock
async def test_submit_bundle_422_returns_the_detail_as_an_error(
    deps: TurnDeps,
) -> None:
    respx.post(BUNDLE_SUBMIT_BACKCHANNEL).mock(
        return_value=refusal(422, "bundle.yaml: [FAIL] kind-not-executable")
    )

    result = await bundle_tools.submit_bundle_impl(deps)

    assert result == {"error": "bundle.yaml: [FAIL] kind-not-executable"}


@respx.mock
async def test_submit_bundle_surfaces_500_as_error(deps: TurnDeps) -> None:
    respx.post(BUNDLE_SUBMIT_BACKCHANNEL).mock(
        return_value=refusal(500, "internal error")
    )

    result = await bundle_tools.submit_bundle_impl(deps)

    assert result == {"error": "POST /agent/bundle/submit failed: internal error"}


@respx.mock
async def test_submit_bundle_surfaces_transport_error(deps: TurnDeps) -> None:
    respx.post(BUNDLE_SUBMIT_BACKCHANNEL).mock(side_effect=httpx.ConnectError("boom"))

    result = await bundle_tools.submit_bundle_impl(deps)

    assert "error" in result


# --- instructions ------------------------------------------------------------


@respx.mock
async def test_bundle_instructions_reach_the_model(project: ProjectDirInfo) -> None:
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    from agent_contract.schemas import AppConfig, ModelConfig, TurnRequest
    from pypsa_app.backend.agent.loop import turn_events

    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = TurnRequest(
        session_id="s1",
        message_id="m1",
        user_id="u1",
        prompt="submit the bundle",
        roles={
            "chat": ModelConfig(
                model="claude-sonnet-4-5",
                api_key="k",
                base_url="https://api.anthropic.com/v1/",
            )
        },
        app=AppConfig(base_url="http://app:8000", turn_token="tok"),
        project=project,
        skills={"study"},
    )
    with tools.agent.override(model=FunctionModel(stream_function=stream_model)):
        [e async for e in turn_events(request)]

    assert received
    instructions = received[0][-1].instructions or ""
    assert "submit_bundle" in instructions
    assert "config changes execute" in instructions


# --- close_study ------------------------------------------------------------

CLOSE_STUDY_BACKCHANNEL = f"http://app:8000/api/v1/projects/{PROJECT_ID}/close-study"


@respx.mock
async def test_close_study_posts_the_run_id(deps: TurnDeps) -> None:
    route = respx.post(CLOSE_STUDY_BACKCHANNEL).mock(return_value=httpx.Response(204))

    result = await bundle_tools.close_study_impl(deps, RUN_ID)

    assert json.loads(route.calls[0].request.content) == {"run_id": RUN_ID}
    assert result == {"closed": True, "run_id": RUN_ID}


@respx.mock
async def test_close_study_refusal_is_an_error_result(deps: TurnDeps) -> None:
    respx.post(CLOSE_STUDY_BACKCHANNEL).mock(
        return_value=refusal(409, "specs.yaml must settle solved_network")
    )

    result = await bundle_tools.close_study_impl(deps, RUN_ID)

    assert result == {"error": "specs.yaml must settle solved_network"}


@pytest.mark.parametrize(
    ("stage", "shown"),
    [("scoping", False), ("pre-bundle", False), ("post-oracle", True)],
)
async def test_close_study_shows_only_at_post_oracle(
    deps: TurnDeps, exec_config, stage: str, *, shown: bool
) -> None:
    deps.exec_config = exec_config
    deps.project = deps.project.model_copy(update={"stage": stage})

    assert ("close_study" in await tool_names(deps)) is shown
