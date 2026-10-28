"""The bundle tool: submit_bundle.

A thin wrapper over the bundle submit service. Visibility is
gated on a study being active, same as the artifact tools.
When the turn also carries a knowledge config, the call fetches the
knowledge checkout first, since the gate resolves the bundle's cited cards
off the shared volume.
"""

import uuid

import pytest
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pypsa_app.backend.agent import bundle_tools
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.errors import (
    ConflictError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import RunStatus
from pypsa_app.backend.schemas.exec import ExecConfig
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.agent.results import AgentBundleSubmitResponse
from tests.helpers.agent import (
    collect_events,
    deps_for,
    local_executor,
    make_turn,
    tool_names,
)
from tests.helpers.agent_llm import patch_build_model
from tests.helpers.agent_services import stub_service

RUN_ID = uuid.UUID("8a3a2e6e-0000-0000-0000-000000000000")
MONITOR_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")

SUCCESS = AgentBundleSubmitResponse(
    run_id=RUN_ID,
    name="bundle-run-1",
    status=RunStatus.QUEUED,
    model="pypsa-eur",
    configfile=".pypsa-app/sessions/s1/runs/1/config.yaml",
    targets=["results/networks/base_s.nc"],
    manifest_path=".pypsa-app/sessions/s1/runs/1/manifest.json",
    monitor_id=MONITOR_ID,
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
def deps(engine_db) -> TurnDeps:
    deps = deps_for(engine_db, skills={"study"})
    deps.project = ProjectDirInfo(
        project_id=str(deps.project_id),
        workflow_url="http://repo",
        workdir=f"/nonexistent/projects/{deps.project_id}",
        stage="post-oracle",
    )
    return deps


@pytest.fixture
def project(deps: TurnDeps) -> ProjectDirInfo:
    assert deps.project is not None
    return deps.project


# --- visibility gate --------------------------------------------------------


async def test_submit_bundle_exposed_when_study_active(deps: TurnDeps) -> None:
    assert "submit_bundle" in await tool_names(deps)


async def test_submit_bundle_hidden_without_study_skill(deps: TurnDeps) -> None:
    deps.skills = set()

    names = await tool_names(deps)

    assert "submit_bundle" not in names
    assert {"list_networks", "save_report"} <= names


# --- submit_bundle_impl -------------------------------------------------------


async def test_submit_bundle_submits_the_sessions_bundle_and_returns_the_run(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    submit = stub_service(
        monkeypatch, turn_actions, "submit_session_bundle", returns=SUCCESS
    )

    result = await bundle_tools.submit_bundle_impl(deps)

    assert submit.kwargs == {"backend": None}
    assert submit.args[2].id == deps.session_id
    assert result == SUCCESS.model_dump(mode="json")
    assert deps.halt == f"monitor {MONITOR_ID} armed on run bundle-run-1"


async def test_submit_bundle_success_hides_every_tool(deps: TurnDeps) -> None:
    """A halted turn hides every tool on the next request, submit_bundle
    included, so the model cannot re-submit in the same turn."""
    deps.halt = f"monitor {MONITOR_ID} armed on run bundle-run-1"

    names = await tool_names(deps)

    assert names == set()


async def test_submit_bundle_refusal_returns_the_detail_as_an_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "submit_session_bundle",
        raises=UnprocessableError("bundle.yaml: [FAIL] kind-not-executable"),
    )

    result = await bundle_tools.submit_bundle_impl(deps)

    assert result == {"error": "bundle.yaml: [FAIL] kind-not-executable"}
    assert deps.halt is None


async def test_submit_bundle_surfaces_a_service_failure_as_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "submit_session_bundle",
        raises=UnavailableError("internal error"),
    )

    result = await bundle_tools.submit_bundle_impl(deps)

    assert result == {"error": "submit_bundle failed: internal error"}


async def test_submit_bundle_surfaces_an_unexpected_exception(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch, turn_actions, "submit_session_bundle", raises=OSError("boom")
    )

    result = await bundle_tools.submit_bundle_impl(deps)

    assert result == {"error": "submit_bundle failed: boom"}


# --- instructions ------------------------------------------------------------


async def test_bundle_instructions_reach_the_model(
    monkeypatch: pytest.MonkeyPatch, project: ProjectDirInfo
) -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = make_turn(prompt="submit the bundle", project=project, skills=["study"])
    patch_build_model(monkeypatch, FunctionModel(stream_function=stream_model))
    await collect_events(request)

    assert received
    instructions = received[0][-1].instructions or ""
    assert "submit_bundle" in instructions
    assert "config changes execute" in instructions


# --- close_study ------------------------------------------------------------


async def test_close_study_closes_the_run_through_the_skills_service(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    close = stub_service(monkeypatch, bundle_tools, "close_study_for_run")

    result = await bundle_tools.close_study_impl(deps, str(RUN_ID))

    assert close.args[2] == RUN_ID
    assert result == {"closed": True, "run_id": str(RUN_ID)}


async def test_close_study_refusal_is_an_error_result(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        bundle_tools,
        "close_study_for_run",
        raises=ConflictError("specs.yaml must settle solved_network"),
    )

    result = await bundle_tools.close_study_impl(deps, str(RUN_ID))

    assert result == {"error": "specs.yaml must settle solved_network"}


async def test_close_study_with_a_bad_run_id_is_an_error_result(
    deps: TurnDeps,
) -> None:
    result = await bundle_tools.close_study_impl(deps, "not-a-uuid")

    assert "run_id" in result["error"]


@pytest.mark.parametrize(
    ("stage", "shown"),
    [("scoping", False), ("pre-bundle", False), ("post-oracle", True)],
)
async def test_close_study_shows_only_at_post_oracle(
    deps: TurnDeps, exec_config, stage: str, *, shown: bool
) -> None:
    deps.exec_config = exec_config
    deps.executor = local_executor()
    deps.project = deps.project.model_copy(update={"stage": stage})

    assert ("close_study" in await tool_names(deps)) is shown
