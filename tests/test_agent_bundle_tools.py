"""The bundle tool: submit_bundle.

Three back-channel steps: stage the submission, dry-run the fold through the
turn's executor, dispatch it by index. Visibility is gated on the session
having a project, same as the artifact tools.
"""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from agent import bundle_tools, tools
from agent.deps import TurnDeps
from agent_contract.schemas import ProjectDirInfo
from runner.percall.executor import ExecResult
from runner.percall.models import ExecConfig
from tests.helpers.agent import tool_names
from tests.helpers.back_channel import refusal

BUNDLE_STAGE_BACKCHANNEL = "http://app:8000/api/v1/agent/bundle/stage"
BUNDLE_SUBMIT_BACKCHANNEL = "http://app:8000/api/v1/agent/bundle/submit"
LIVE_RUN_BACKCHANNEL = "http://app:8000/api/v1/agent/workdir/live-run"
PROJECT_ID = "11111111-1111-1111-1111-111111111111"
FIXTURE_ROOT = Path(__file__).parent / "fixtures" / "knowledge"

RUN_ID = "8a3a2e6e-0000-0000-0000-000000000000"
RUN_DIR = ".pypsa-app/sessions/s1/runs/1"
FLAGS = ["--workflow-profile", "none", "--cores", "4"]
TARGET = "results/study/networks/solved_2040.nc"

STAGE_BODY = {
    "submission": 1,
    "model": "pypsa-eur",
    "configfile": f"{RUN_DIR}/config.yaml",
    "scenarios_file": f"{RUN_DIR}/scenarios.yaml",
    "run_names": ["study"],
    "targets": [TARGET],
    "snakemake_args": [*FLAGS, TARGET],
    "shared_resources": {
        "policy": "base",
        "exclude": [],
        "reason": "",
        "unshared_keys": [],
    },
    "manifest_path": "runs/1/manifest.json",
    "staged_files": [{"path": "rules/x.smk", "role": "rule", "origin": "1/2"}],
    "bundle_sha256": "ab" * 32,
}

SUCCESS_BODY = {
    "submission": 1,
    "model": "pypsa-eur",
    "run_id": RUN_ID,
    "name": "bundle-run-1",
    "status": "queued",
    "configfile": ".pypsa-app/sessions/s1/runs/1/config.yaml",
    "scenarios_file": ".pypsa-app/sessions/s1/runs/1/scenarios.yaml",
    "run_names": ["study"],
    "targets": ["results/study/networks/solved_2040.nc"],
    "shared_resources": {
        "policy": "base",
        "exclude": [],
        "reason": "",
        "unshared_keys": [],
    },
    "manifest_path": "runs/1/manifest.json",
    "staged_files": [],
    "monitor_id": "mon-1",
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


class RecordingExecutor:
    """Records every run call; answers with the configured exit code."""

    shadows_app_dir = False

    def __init__(self, *, exit_code: int = 0, stderr: str = "") -> None:
        self.calls: list[dict[str, Any]] = []
        self.exit_code = exit_code
        self.stderr = stderr

    async def run(self, argv, cwd, timeout, output_cap, **kw) -> ExecResult:  # noqa: ASYNC109 protocol
        del cwd, timeout, output_cap
        self.calls.append({"argv": argv, **kw})
        return ExecResult(
            stdout="Building DAG of jobs...",
            stderr=self.stderr,
            exit_code=self.exit_code,
            truncated=False,
            timed_out=False,
        )


def _with_exec(deps: TurnDeps, workdir: Path, executor: RecordingExecutor) -> None:
    workdir.mkdir(parents=True, exist_ok=True)
    assert deps.project is not None
    deps.project.workdir = str(workdir)
    deps.exec_config = ExecConfig(
        python="python3",
        timeout=30,
        output_cap=4096,
        default_repo_url="http://repo",
        dryrun_timeout=900,
        report_run_timeout=600,
    )
    deps.executor = executor


def _stage_and_submit() -> tuple[respx.Route, respx.Route]:
    respx.get(LIVE_RUN_BACKCHANNEL).mock(
        return_value=httpx.Response(
            200,
            json={"run_id": None, "status": None, "name": None, "cancellable": False},
        )
    )
    stage = respx.post(BUNDLE_STAGE_BACKCHANNEL).mock(
        return_value=httpx.Response(201, json=STAGE_BODY)
    )
    submit = respx.post(BUNDLE_SUBMIT_BACKCHANNEL).mock(
        return_value=httpx.Response(201, json=SUCCESS_BODY)
    )
    return stage, submit


# --- visibility gate --------------------------------------------------------


async def test_submit_bundle_exposed_when_study_active(deps: TurnDeps) -> None:
    assert "submit_bundle" in await tool_names(deps)


async def test_submit_bundle_hidden_at_scoping(deps: TurnDeps) -> None:
    assert deps.project is not None
    deps.project.stage = "scoping"

    assert "submit_bundle" not in await tool_names(deps)


async def test_submit_bundle_hidden_without_a_project(deps: TurnDeps) -> None:
    deps.project = None

    names = await tool_names(deps)

    assert "submit_bundle" not in names
    assert {"list_networks", "load_skill"} <= names


# --- submit_bundle_impl -------------------------------------------------------


@respx.mock
async def test_submit_bundle_stages_then_dispatches_by_index(
    deps: TurnDeps,
) -> None:
    """Without an exec runtime the dry run is skipped, said so, and the
    staged submission is dispatched by its index."""
    stage, submit = _stage_and_submit()

    result = await bundle_tools.submit_bundle_impl(deps, "z3")

    assert json.loads(stage.calls[0].request.content) == {"backend": "z3"}
    assert json.loads(submit.calls[0].request.content) == {
        "backend": "z3",
        "submission": 1,
    }
    assert result == {
        **SUCCESS_BODY,
        "dry_run": {
            "status": "skipped",
            "reason": "no exec runtime in this deployment",
        },
    }
    assert deps.halt == "monitor mon-1 armed on run bundle-run-1"


@respx.mock
async def test_submit_bundle_dry_runs_the_staged_fold_before_dispatch(
    deps: TurnDeps, tmp_path: Path
) -> None:
    """The dry run is the run's own command, minus execution: `-n` over the
    staged config with the profile's flags and every target, run before the
    dispatch and reported on the result."""
    executor = RecordingExecutor()
    _with_exec(deps, tmp_path / "project", executor)
    stage, submit = _stage_and_submit()

    result = await bundle_tools.submit_bundle_impl(deps)

    (call,) = executor.calls
    assert call["argv"] == [
        "pixi",
        "run",
        "snakemake",
        "-n",
        "--configfile",
        f"{RUN_DIR}/config.yaml",
        *FLAGS,
        TARGET,
    ]
    assert call["job"] == "dryrun"
    assert call["stage"] is None
    assert stage.called
    assert submit.called
    assert result["dry_run"] == {"status": "passed"}
    assert result["run_id"] == RUN_ID


@respx.mock
async def test_a_failed_dry_run_returns_the_tail_and_never_dispatches(
    deps: TurnDeps, tmp_path: Path
) -> None:
    executor = RecordingExecutor(
        exit_code=1, stderr="NameError: name 'networks' is not defined"
    )
    _with_exec(deps, tmp_path / "project", executor)
    _stage, submit = _stage_and_submit()

    result = await bundle_tools.submit_bundle_impl(deps)

    assert not submit.called
    assert result["submission"] == 1
    assert "dry run failed (submission 1)" in result["error"]
    assert "NameError: name 'networks' is not defined" in result["error"]
    assert "compile_bundle" in result["error"]
    assert deps.halt is None


@respx.mock
async def test_an_executor_shadowing_the_app_dir_gets_the_submission_files(
    deps: TurnDeps, tmp_path: Path
) -> None:
    """Under the microVM the guest sees an empty scratch over .pypsa-app, so
    the fold the dry run must read goes through `stage`, read off the host."""
    executor = RecordingExecutor()
    executor.shadows_app_dir = True
    workdir = tmp_path / "project"
    _with_exec(deps, workdir, executor)
    run_dir = workdir / RUN_DIR
    (run_dir / "rules").mkdir(parents=True)
    (run_dir / "config.yaml").write_text("countries: [SE]\n")
    (run_dir / "scenarios.yaml").write_text("study: {}\n")
    (run_dir / "rules" / "x.smk").write_text("rule x:\n    shell: 'true'\n")
    _stage_and_submit()

    await bundle_tools.submit_bundle_impl(deps)

    (call,) = executor.calls
    assert call["stage"] == {
        f"{RUN_DIR}/config.yaml": "countries: [SE]\n",
        f"{RUN_DIR}/scenarios.yaml": "study: {}\n",
        f"{RUN_DIR}/rules/x.smk": "rule x:\n    shell: 'true'\n",
    }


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
    """The gate runs at staging, so a refusal comes back from the stage call."""
    respx.post(BUNDLE_STAGE_BACKCHANNEL).mock(
        return_value=httpx.Response(
            422, json={"detail": "bundle.yaml: [FAIL] core-file-change"}
        )
    )
    submit = respx.post(BUNDLE_SUBMIT_BACKCHANNEL)

    result = await bundle_tools.submit_bundle_impl(deps)

    assert result == {"error": "bundle.yaml: [FAIL] core-file-change"}
    assert not submit.called


@respx.mock
async def test_submit_bundle_surfaces_500_as_error(deps: TurnDeps) -> None:
    respx.post(BUNDLE_STAGE_BACKCHANNEL).mock(
        return_value=refusal(500, "internal error")
    )

    result = await bundle_tools.submit_bundle_impl(deps)

    assert result == {"error": "POST /agent/bundle/stage failed: internal error"}


@respx.mock
async def test_submit_bundle_surfaces_a_dispatch_refusal(deps: TurnDeps) -> None:
    respx.post(BUNDLE_STAGE_BACKCHANNEL).mock(
        return_value=httpx.Response(201, json=STAGE_BODY)
    )
    respx.post(BUNDLE_SUBMIT_BACKCHANNEL).mock(
        return_value=httpx.Response(422, json={"detail": "stale-submission: edited"})
    )

    result = await bundle_tools.submit_bundle_impl(deps)

    assert result == {"error": "stale-submission: edited"}


@respx.mock
async def test_submit_bundle_surfaces_transport_error(deps: TurnDeps) -> None:
    respx.post(BUNDLE_STAGE_BACKCHANNEL).mock(side_effect=httpx.ConnectError("boom"))

    result = await bundle_tools.submit_bundle_impl(deps)

    assert "error" in result


# --- instructions ------------------------------------------------------------


@respx.mock
async def test_bundle_instructions_reach_the_model(project: ProjectDirInfo) -> None:
    from pydantic_ai.models.function import AgentInfo, FunctionModel

    from agent.loop import turn_events
    from agent_contract.schemas import AppConfig, ModelConfig, TurnRequest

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
    # The fixture project sits at pre-bundle, whose block names the submit.
    assert "Stage: pre-bundle." in instructions
    assert "submit_bundle" in instructions


async def test_submit_bundle_hidden_without_the_study_skill(deps: TurnDeps) -> None:
    """Light mode: past scoping but without the study skill, no bundle tool."""
    deps.skills = frozenset()

    assert "submit_bundle" not in await tool_names(deps)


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
