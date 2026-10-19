"""The bundle tool: submit_bundle.

Three steps, each through a service: stage the submission, dry-run the
fold through the turn's executor, dispatch it by index. Visibility is gated
on the session having a project, same as the artifact tools.
"""

import uuid
from pathlib import Path
from typing import Any

import pytest
from pydantic_ai.models.function import AgentInfo, FunctionModel

from pypsa_app.backend.agent import bundle_tools, tools
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.agent import bundle_actions
from pypsa_app.backend.services.agent.results import (
    AgentBundleStageResponse,
    AgentBundleSubmitResponse,
)
from runner.percall.executor import ExecResult
from runner.percall.models import ExecConfig
from tests.helpers.agent import collect_events, deps_for, make_turn, tool_names
from tests.helpers.agent_services import Stub, stub_service

RUN_ID = uuid.UUID("8a3a2e6e-0000-0000-0000-000000000000")
MONITOR_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
RUN_DIR = ".pypsa-app/sessions/s1/runs/1"
FLAGS = ["--workflow-profile", "none", "--cores", "4"]
TARGET = "results/study/networks/solved_2040.nc"

STAGED = AgentBundleStageResponse.model_validate(
    {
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
)

SUCCESS = AgentBundleSubmitResponse.model_validate(
    {
        "submission": 1,
        "model": "pypsa-eur",
        "run_id": str(RUN_ID),
        "name": "bundle-run-1",
        "status": "QUEUED",
        "configfile": f"{RUN_DIR}/config.yaml",
        "scenarios_file": f"{RUN_DIR}/scenarios.yaml",
        "run_names": ["study"],
        "targets": [TARGET],
        "shared_resources": {
            "policy": "base",
            "exclude": [],
            "reason": "",
            "unshared_keys": [],
        },
        "manifest_path": "runs/1/manifest.json",
        "staged_files": [],
        "monitor_id": str(MONITOR_ID),
    }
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
        stage="pre-bundle",
    )
    return deps


@pytest.fixture
def project(deps: TurnDeps) -> ProjectDirInfo:
    assert deps.project is not None
    return deps.project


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


def _stage_and_submit(monkeypatch: pytest.MonkeyPatch) -> tuple[Stub, Stub]:
    stage = stub_service(
        monkeypatch, bundle_actions, "stage_session_bundle", returns=STAGED
    )
    submit = stub_service(
        monkeypatch, bundle_actions, "submit_session_bundle", returns=SUCCESS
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


async def test_submit_bundle_stages_then_dispatches_by_index(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without an exec runtime the dry run is skipped, said so, and the
    staged submission is dispatched by its index."""
    stage, submit = _stage_and_submit(monkeypatch)

    result = await bundle_tools.submit_bundle_impl(deps, "z3")

    assert stage.kwargs == {"backend": "z3"}
    assert stage.args[2].id == deps.session_id
    assert submit.kwargs == {"backend": "z3", "submission": 1}
    assert submit.args[2].id == deps.session_id
    assert result == {
        **SUCCESS.model_dump(mode="json"),
        "dry_run": {
            "status": "skipped",
            "reason": "no exec runtime in this deployment",
        },
    }
    assert deps.halt == f"monitor {MONITOR_ID} armed on run bundle-run-1"


async def test_submit_bundle_dry_runs_the_staged_fold_before_dispatch(
    deps: TurnDeps, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The dry run is the run's own command, minus execution: `-n` over the
    staged config with the profile's flags and every target, run before the
    dispatch and reported on the result."""
    executor = RecordingExecutor()
    _with_exec(deps, tmp_path / "project", executor)
    stage, submit = _stage_and_submit(monkeypatch)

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
    assert result["run_id"] == str(RUN_ID)


async def test_a_failed_dry_run_returns_the_tail_and_never_dispatches(
    deps: TurnDeps, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executor = RecordingExecutor(
        exit_code=1, stderr="NameError: name 'networks' is not defined"
    )
    _with_exec(deps, tmp_path / "project", executor)
    _stage, submit = _stage_and_submit(monkeypatch)

    result = await bundle_tools.submit_bundle_impl(deps)

    assert not submit.called
    assert result["submission"] == 1
    assert "dry run failed (submission 1)" in result["error"]
    assert "NameError: name 'networks' is not defined" in result["error"]
    assert "compile_bundle" in result["error"]
    assert deps.halt is None


async def test_an_executor_shadowing_the_app_dir_gets_the_submission_files(
    deps: TurnDeps, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
    _stage_and_submit(monkeypatch)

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
    deps.halt = f"monitor {MONITOR_ID} armed on run bundle-run-1"

    names = await tool_names(deps)

    assert names == set()


async def test_submit_bundle_refusal_returns_the_detail_as_an_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The gate runs at staging, so a refusal comes back from the stage call."""
    stub_service(
        monkeypatch,
        bundle_actions,
        "stage_session_bundle",
        raises=DomainError("bundle.yaml: [FAIL] core-file-change", status_code=422),
    )
    submit = stub_service(monkeypatch, bundle_actions, "submit_session_bundle")

    result = await bundle_tools.submit_bundle_impl(deps)

    assert result == {"error": "bundle.yaml: [FAIL] core-file-change"}
    assert not submit.called
    assert deps.halt is None


async def test_submit_bundle_surfaces_a_service_failure_as_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        bundle_actions,
        "stage_session_bundle",
        raises=DomainError("internal error", status_code=500),
    )

    result = await bundle_tools.submit_bundle_impl(deps)

    assert result == {"error": "stage_bundle failed: internal error"}


async def test_submit_bundle_surfaces_a_dispatch_refusal(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, bundle_actions, "stage_session_bundle", returns=STAGED)
    stub_service(
        monkeypatch,
        bundle_actions,
        "submit_session_bundle",
        raises=DomainError("stale-submission: edited", status_code=422),
    )

    result = await bundle_tools.submit_bundle_impl(deps)

    assert result == {"error": "stale-submission: edited"}


async def test_submit_bundle_surfaces_a_dispatch_failure(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, bundle_actions, "stage_session_bundle", returns=STAGED)
    stub_service(
        monkeypatch,
        bundle_actions,
        "submit_session_bundle",
        raises=DomainError("internal error", status_code=500),
    )

    result = await bundle_tools.submit_bundle_impl(deps)

    assert result == {"error": "submit_bundle failed: internal error"}


async def test_submit_bundle_surfaces_an_unexpected_exception(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch, bundle_actions, "stage_session_bundle", raises=OSError("boom")
    )

    result = await bundle_tools.submit_bundle_impl(deps)

    assert result == {"error": "stage_bundle failed: boom"}


# --- instructions ------------------------------------------------------------


async def test_bundle_instructions_reach_the_model(project: ProjectDirInfo) -> None:
    received: list[list] = []

    async def stream_model(messages, info: AgentInfo):
        received.append(list(messages))
        yield "ok"

    request = make_turn(prompt="submit the bundle", project=project, skills=["study"])
    with tools.agent.override(model=FunctionModel(stream_function=stream_model)):
        await collect_events(request)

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
        raises=DomainError("specs.yaml must settle solved_network", status_code=409),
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
    deps.project = deps.project.model_copy(update={"stage": stage})

    assert ("close_study" in await tool_names(deps)) is shown
