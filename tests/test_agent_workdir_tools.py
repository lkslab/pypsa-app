"""Exec tools run and edit inside the session's project directory."""

import re
import uuid
from pathlib import Path

import pytest
from pydantic_ai import ModelRetry
from pydantic_ai.models.test import TestModel

from pypsa_app.backend.agent import calls, exec_tools, project_tools, tools, workdir
from pypsa_app.backend.agent.calls import workflow_not_ready
from pypsa_app.backend.agent.prompt import compose, project_instructions_text
from pypsa_app.backend.agent.tools import TurnDeps
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel.workdir import WorkflowNotReadyError
from pypsa_app.backend.models import User, UserStatus
from pypsa_app.backend.schemas.agent import MonitorResponse
from pypsa_app.backend.schemas.project import WorkflowStatusResponse
from pypsa_app.backend.schemas.turn import (
    ArmedMonitor,
    MonitorContext,
    ProjectDirInfo,
)
from pypsa_app.backend.services.agent import turn_actions, workdir_actions
from pypsa_app.backend.services.agent.results import (
    AgentLiveRunResponse,
    AgentNetworkListed,
    AgentNetworkQueryResponse,
    AgentRunCancelResponse,
    AgentRunCreatedResponse,
    AgentRunStatusResponse,
    AgentWorkflowClonedResponse,
    AgentWorkflowConfigsResponse,
)
from pypsa_app.backend.services.projects.workflow import WorkflowReadyError
from runner.percall.executor import (
    ExecResult,
    LocalExecutor,
    VmBusyError,
)
from runner.percall.models import ExecConfig
from runner.percall.policy import MountPolicy
from tests.helpers.agent import deps_for, run_context, tool_names
from tests.helpers.agent_services import Stub, stub_service

PROJECT_ID = "11111111-1111-1111-1111-111111111111"
CHARTS = ".pypsa-app/charts/"
LIVE_ID = "22222222-2222-2222-2222-222222222222"
MONITOR_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")
STARTED = "2026-01-01T00:00:00"


def _workflow(monkeypatch: pytest.MonkeyPatch, **fields: object):
    return stub_service(
        monkeypatch,
        calls,
        "workflow_status",
        returns=WorkflowStatusResponse(**fields),
    )


def _live_run(monkeypatch: pytest.MonkeyPatch, *, cancellable: bool | None):
    """The live run the write guard sees: none when ``cancellable`` is None."""
    response = (
        AgentLiveRunResponse(run_id=None, status=None, name=None, cancellable=False)
        if cancellable is None
        else AgentLiveRunResponse(
            run_id=uuid.UUID(LIVE_ID),
            status="RUNNING",
            name="base",
            cancellable=cancellable,
        )
    )
    return stub_service(monkeypatch, turn_actions, "session_live_run", returns=response)


def _run_view(run_id: str, **fields: object) -> AgentRunStatusResponse:
    return AgentRunStatusResponse(
        run_id=uuid.UUID(run_id),
        kind="run",
        cancelling=False,
        dispatched_by_session=True,
        **{"status": "RUNNING", **fields},
    )


def _monitor(
    kind: str = "run", name: str = "config.yaml", subject: uuid.UUID | None = None
) -> MonitorResponse:
    return MonitorResponse(
        id=MONITOR_ID,
        kind=kind,
        subject_id=subject or uuid.uuid4(),
        name=name,
        state="armed",
        started_at=STARTED,
    )


def _cloned() -> AgentWorkflowClonedResponse:
    return AgentWorkflowClonedResponse(task_id="t1", monitor_id=MONITOR_ID)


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
def project(tmp_path: Path) -> ProjectDirInfo:
    # The agent works in place, so the project directory already exists on disk.
    workdir = tmp_path / "projects" / PROJECT_ID
    workdir.mkdir(parents=True)
    return ProjectDirInfo(
        project_id=PROJECT_ID,
        workflow_url="http://repo",
        workdir=str(workdir),
        stage="post-oracle",
    )


@pytest.fixture
def deps(engine_db, exec_config: ExecConfig, project: ProjectDirInfo) -> TurnDeps:
    return deps_for(
        engine_db,
        exec_config=exec_config,
        project=project,
        executor=LocalExecutor(),
    )


def _project_path(deps: TurnDeps) -> Path:
    return Path(deps.project.workdir)


def _missing_project_deps(db, exec_config: ExecConfig, tmp_path: Path) -> TurnDeps:
    missing = ProjectDirInfo(
        project_id=PROJECT_ID,
        workflow_url="http://repo",
        workdir=str(tmp_path / "projects" / "missing"),
    )
    return deps_for(
        db, exec_config=exec_config, project=missing, executor=LocalExecutor()
    )


async def test_exec_tools_refuse_before_the_workflow_exists(
    engine_db, exec_config: ExecConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A launcher-fresh project has no workdir on disk yet, and the exec
    tools must say so instead of leaking the subprocess errno. `absent` with
    no armed clone monitor is the ordinary case, nothing has ever tried to
    clone it, so this just points at clone_workflow."""
    _workflow(monkeypatch, status="absent")
    deps = _missing_project_deps(engine_db, exec_config, tmp_path)

    with pytest.raises(
        ModelRetry, match="workflow not ready, call clone_workflow first"
    ):
        await exec_tools.run_shell_impl(deps, "ls")
    assert deps.halt is None


async def test_exec_tools_refuse_when_the_clone_failed(
    engine_db, exec_config: ExecConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _workflow(monkeypatch, status="failed", error="git clone timed out")
    deps = _missing_project_deps(engine_db, exec_config, tmp_path)

    with pytest.raises(
        ModelRetry,
        match=re.escape(
            "workflow clone failed: git clone timed out. Call clone_workflow to retry."
        ),
    ):
        await exec_tools.run_shell_impl(deps, "ls")
    assert deps.halt is None


async def test_exec_tools_refuse_and_halt_when_the_clone_is_armed(
    engine_db, exec_config: ExecConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`cloning` with an armed clone-task monitor names it and halts, the
    session resumes on its own once the clone lands, so the exec tool must
    not offer the model anything else to try this turn."""
    _workflow(monkeypatch, status="cloning")
    deps = _missing_project_deps(engine_db, exec_config, tmp_path)
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id="mon-1",
                kind="task",
                subject_id="task-1",
                name="workflow clone",
                started_at=STARTED,
            )
        ]
    )

    with pytest.raises(
        ModelRetry,
        match=(
            "workflow not ready: monitor mon-1 on the clone task is armed, "
            "the session resumes when it lands"
        ),
    ):
        await exec_tools.run_shell_impl(deps, "ls")
    assert deps.halt == "monitor mon-1 armed on task workflow clone"


async def test_exec_tools_refuse_without_halting_on_an_unrelated_task_monitor(
    engine_db, exec_config: ExecConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An armed task monitor that is not the clone (e.g. a bundle-run task
    the model itself armed) must not be mistaken for the clone monitor, the
    workflow is still just cloning and unwatched from this tool's view."""
    _workflow(monkeypatch, status="cloning")
    deps = _missing_project_deps(engine_db, exec_config, tmp_path)
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id="mon-2",
                kind="task",
                subject_id="task-2",
                name="some other task",
                started_at=STARTED,
            )
        ]
    )

    with pytest.raises(ModelRetry, match="workflow clone in progress, wait for it"):
        await exec_tools.run_shell_impl(deps, "ls")
    assert deps.halt is None


async def test_workflow_not_ready_surfaces_a_failed_status_read_as_error_dict(
    engine_db, exec_config: ExecConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed workflow status read comes back refusal-shaped instead of raising."""
    stub_service(
        monkeypatch,
        calls,
        "workflow_status",
        raises=DomainError("internal error", status_code=500),
    )
    deps = _missing_project_deps(engine_db, exec_config, tmp_path)

    result = await workflow_not_ready(deps)

    assert result == {
        "error": (
            "Could not read the workflow status: workflow_status failed: internal error"
        )
    }
    assert deps.halt is None


async def test_run_python_executes_in_the_project(deps: TurnDeps) -> None:
    path = _project_path(deps)

    result = await workdir.run_python_impl(
        deps, "open('out.txt', 'w').write('hi')\nprint('done')"
    )

    assert result["exit_code"] == 0
    assert result["stdout"].strip() == "done"
    assert result["timed_out"] is False
    assert (path / "out.txt").read_text() == "hi"
    assert list(path.glob("*.py")) == []


async def test_run_python_stages_the_script_through_the_executor(
    deps: TurnDeps,
) -> None:
    """The agent process never writes the temp script into the project tree.
    The executor gets it via `stage`, keyed under `.pypsa-app`."""
    rec = RecordingExecutor()
    deps.executor = rec

    await workdir.run_python_impl(deps, "print(1)")

    [call] = rec.calls
    [(rel, staged)] = call["stage"].items()
    assert rel.startswith(".pypsa-app/")
    assert rel.endswith(".py")
    assert staged == "print(1)"
    assert call["argv"] == [
        deps.exec_config.python,
        str(_project_path(deps) / rel),
    ]
    assert list(_project_path(deps).rglob("*")) == []


async def test_run_python_runs_as_the_tool_job_class(deps: TurnDeps) -> None:
    rec = RecordingExecutor()
    deps.executor = rec

    await workdir.run_python_impl(deps, "print(1)")

    assert rec.calls[0]["job"] == "tool"
    assert rec.calls[0]["timeout"] == deps.exec_config.timeout


async def test_run_python_output_cap_truncates(deps: TurnDeps) -> None:
    deps.exec_config.output_cap = 64

    result = await workdir.run_python_impl(deps, "print('x' * 5000)")

    assert result["truncated"] is True
    assert len(result["stdout"]) <= 64


async def test_run_shell_runs_in_the_project(deps: TurnDeps) -> None:
    (_project_path(deps) / "config.yaml").write_text("co2: 0.1\n")

    result = await exec_tools.run_shell_impl(deps, "ls")

    assert result["exit_code"] == 0
    assert "config.yaml" in result["stdout"]


def _plant(deps: TurnDeps, rel: str, content: str) -> None:
    target = _project_path(deps) / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)


async def _write_chart(deps: TurnDeps, rel: str, content: str) -> dict:
    return await workdir.write_file_impl(deps, rel, content, app_prefix=CHARTS)


async def test_file_round_trip_and_parent_dirs(deps: TurnDeps) -> None:
    path = _project_path(deps)

    written = await _write_chart(deps, f"{CHARTS}sub/dir/note.json", "hello")

    assert written["bytes_written"] == 5
    assert (path / CHARTS / "sub/dir/note.json").read_text() == "hello"
    assert await workdir.read_file_impl(deps, f"{CHARTS}sub/dir/note.json") == "hello"


async def test_read_file_caps_content(deps: TurnDeps) -> None:
    deps.exec_config.output_cap = 10
    (_project_path(deps) / "big.txt").write_text("y" * 100)

    content = await workdir.read_file_impl(deps, "big.txt")

    assert content.startswith("y" * 10)
    assert content.endswith("...[truncated]")


@pytest.mark.parametrize("bad_path", ["../escape.txt", "/etc/passwd"])
async def test_file_tools_reject_escapes(deps: TurnDeps, bad_path: str) -> None:
    with pytest.raises(ModelRetry):
        await workdir.read_file_impl(deps, bad_path)
    with pytest.raises(ModelRetry):
        await _write_chart(deps, bad_path, "x")


async def test_file_tools_reject_symlink_escape(deps: TurnDeps, tmp_path: Path) -> None:
    path = _project_path(deps)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (path / "link.txt").symlink_to(outside)

    with pytest.raises(ModelRetry):
        await workdir.read_file_impl(deps, "link.txt")
    with pytest.raises(ModelRetry):
        await _write_chart(deps, "link.txt", "overwritten")
    assert outside.read_text() == "secret"


@pytest.mark.parametrize(
    "rel",
    [
        "config/config.default.yaml",
        "Snakefile",
        "rules/solve.smk",
        ".git/config",
        ".pypsa-app/project.json",
        ".pypsa-app/sessions/s/runs/1/config.yaml",
        "config/.hidden",
    ],
)
async def test_write_file_refuses_every_path_outside_the_charts_dir(
    deps: TurnDeps, rel: str
) -> None:
    """The checkout is read-only to the tools: config, rules and the app's own
    state alike. A run's inputs change through bundle.yaml."""
    target = _project_path(deps) / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("original")

    with pytest.raises(ModelRetry, match="read-only"):
        await _write_chart(deps, rel, "planted")
    assert target.read_text() == "original"


async def test_write_file_refuses_a_symlink_out_of_the_charts_dir(
    deps: TurnDeps,
) -> None:
    path = _project_path(deps)
    git_config = path / ".git" / "config"
    git_config.parent.mkdir()
    git_config.write_text("[core]\n")
    (path / CHARTS).mkdir(parents=True)
    (path / CHARTS / "settings.json").symlink_to(git_config)
    (path / CHARTS / "cfg").symlink_to(path / ".git")

    for link_path in (f"{CHARTS}settings.json", f"{CHARTS}cfg/config"):
        with pytest.raises(ModelRetry, match="read-only"):
            await _write_chart(deps, link_path, "planted")
    assert git_config.read_text() == "[core]\n"


async def test_write_file_accepts_a_dotdot_that_stays_in_the_charts_dir(
    deps: TurnDeps,
) -> None:
    await _write_chart(deps, f"{CHARTS}sub/../note.json", "ok")

    assert (_project_path(deps) / CHARTS / "note.json").read_text() == "ok"


async def test_write_file_under_the_charts_dir_lands_on_the_host(
    deps: TurnDeps,
) -> None:
    """The charts dir is app state the analyst owns, written on the host even
    under the microVM (whose app-dir shadow is thrown away)."""
    recorder = RecordingExecutor()
    deps.executor = recorder

    result = await _write_chart(deps, f"{CHARTS}fig.json", "{}")

    assert result == {"path": f"{CHARTS}fig.json", "bytes_written": 2}
    assert (_project_path(deps) / CHARTS / "fig.json").read_text() == "{}"
    assert recorder.calls == []


async def test_write_file_nests_and_read_file_still_reads_dot_paths(
    deps: TurnDeps,
) -> None:
    path = _project_path(deps)
    (path / ".snakemake" / "log").mkdir(parents=True)
    (path / ".snakemake" / "log" / "run.log").write_text("hello")
    (path / ".pypsa-app").mkdir()
    (path / ".pypsa-app" / "project.json").write_text('{"id": "p"}')

    await _write_chart(deps, f"{CHARTS}sub/file.json", "{}")

    assert (path / CHARTS / "sub/file.json").read_text() == "{}"
    assert (
        await workdir.read_file_impl(deps, ".pypsa-app/project.json") == '{"id": "p"}'
    )
    assert await exec_tools.read_file_impl(deps, ".snakemake/log/run.log") == "hello"


async def test_exec_read_file_refuses_the_app_control_dir(deps: TurnDeps) -> None:
    path = _project_path(deps)
    (path / ".pypsa-app").mkdir()
    (path / ".pypsa-app" / "project.json").write_text('{"id": "p"}')

    with pytest.raises(ModelRetry, match=r"\.pypsa-app"):
        await exec_tools.read_file_impl(deps, ".pypsa-app/project.json")


async def test_exec_read_file_refuses_the_app_control_dir_in_any_case(
    deps: TurnDeps,
) -> None:
    path = _project_path(deps)
    (path / ".pypsa-app").mkdir()
    (path / ".pypsa-app" / "project.json").write_text('{"id": "p"}')

    with pytest.raises(ModelRetry, match=r"app-internal"):
        await exec_tools.read_file_impl(deps, ".PYPSA-APP/project.json")


class RecordingExecutor:
    """Records every run call and returns a canned success result.

    Shadows the app dir like the microVM backing, so the checkout is mounted
    read-only on every call.
    """

    shadows_app_dir = True

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def run(
        self,
        argv,
        cwd,
        timeout,  # noqa: ASYNC109 matches the Executor protocol
        output_cap,
        *,
        job="tool",
        stage=None,
        policy=MountPolicy(),
    ):
        self.calls.append(
            {
                "argv": argv,
                "cwd": cwd,
                "timeout": timeout,
                "output_cap": output_cap,
                "job": job,
                "stage": dict(stage or {}),
                "workdir_readonly": policy.workdir_readonly,
            }
        )
        return ExecResult(
            stdout="dry run", stderr="", exit_code=0, truncated=False, timed_out=False
        )


class BusyExecutor:
    """Always raises VmBusyError, simulating admission exhaustion."""

    shadows_app_dir = True

    async def run(
        self,
        argv,
        cwd,
        timeout,  # noqa: ASYNC109 matches the Executor protocol
        output_cap,
        *,
        job="tool",
        stage=None,
        policy=None,
    ):
        raise VmBusyError("no VM slot available, try again shortly")


async def test_run_shell_idle_still_passes_a_read_only_workdir(
    deps: TurnDeps,
) -> None:
    """The checkout is never writable from a tool call, live run or not."""
    recorder = RecordingExecutor()
    deps.executor = recorder

    await exec_tools.run_shell_impl(deps, "ls")

    assert recorder.calls[0]["workdir_readonly"] is True


async def test_run_shell_while_live_passes_a_read_only_workdir(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _live_run(monkeypatch, cancellable=True)
    recorder = RecordingExecutor()
    deps.executor = recorder

    await exec_tools.run_shell_impl(deps, "ls")

    assert recorder.calls[0]["workdir_readonly"] is True


async def test_run_shell_under_local_executor_while_live_reports_the_refusal(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _live_run(monkeypatch, cancellable=True)

    result = await exec_tools.run_shell_impl(deps, "ls")

    assert "A run is live on this project" in result["error"]


async def test_dry_run_while_live_passes_a_read_only_workdir(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    _live_run(monkeypatch, cancellable=True)
    recorder = RecordingExecutor()
    deps.executor = recorder

    await exec_tools.snakemake_impl(deps)

    assert recorder.calls[0]["job"] == "dryrun"
    assert recorder.calls[0]["workdir_readonly"] is True


async def test_run_shell_reports_a_live_run_lookup_failure_as_an_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "session_live_run",
        raises=DomainError("boom", status_code=500),
    )
    recorder = RecordingExecutor()
    deps.executor = recorder

    result = await exec_tools.run_shell_impl(deps, "ls")

    assert "error" in result
    assert recorder.calls == []


async def test_run_python_reports_executor_error_as_error_dict(
    deps: TurnDeps,
) -> None:
    deps.executor = BusyExecutor()

    result = await workdir.run_python_impl(deps, "print(1)")

    assert result == {"error": "no VM slot available, try again shortly"}


async def test_run_shell_reports_executor_error_as_error_dict(deps: TurnDeps) -> None:
    deps.executor = BusyExecutor()

    result = await exec_tools.run_shell_impl(deps, "ls")

    assert result == {"error": "no VM slot available, try again shortly"}


async def test_snakemake_dry_run_reports_executor_error_as_error_dict(
    deps: TurnDeps,
) -> None:
    deps.executor = BusyExecutor()

    result = await exec_tools.snakemake_impl(deps, configfile="config.yaml")

    assert result == {"error": "no VM slot available, try again shortly"}


async def test_snakemake_dry_run_builds_argv_with_n_first(deps: TurnDeps) -> None:
    rec = RecordingExecutor()
    deps.executor = rec

    result = await exec_tools.snakemake_impl(
        deps, targets=["all"], configfile="config.yaml", extra_args=["-p"]
    )

    argv = rec.calls[0]["argv"]
    # The "--" keeps the target out of --configfile's nargs list.
    assert argv == [
        "pixi",
        "run",
        "snakemake",
        "-n",
        "--configfile",
        "config.yaml",
        "-p",
        "--",
        "all",
    ]
    assert result["exit_code"] == 0


async def test_snakemake_dry_run_keeps_n_even_with_conflicting_args(
    deps: TurnDeps,
) -> None:
    rec = RecordingExecutor()
    deps.executor = rec

    await exec_tools.snakemake_impl(deps, extra_args=["--forceall", "--cores", "8"])

    argv = rec.calls[0]["argv"]
    assert argv[:4] == ["pixi", "run", "snakemake", "-n"]
    assert argv == ["pixi", "run", "snakemake", "-n", "--forceall", "--cores", "8"]


async def test_snakemake_dry_run_spawns_the_pixi_path_setting(
    deps: TurnDeps,
) -> None:
    rec = RecordingExecutor()
    deps.executor = rec
    deps.exec_config = deps.exec_config.model_copy(
        update={"pixi_path": "/opt/pixi/bin/pixi"}
    )

    await exec_tools.snakemake_impl(deps)

    assert rec.calls[0]["argv"][:4] == ["/opt/pixi/bin/pixi", "run", "snakemake", "-n"]


async def test_snakemake_dry_run_names_a_missing_pixi(
    deps: TurnDeps, monkeypatch
) -> None:
    # The local executor spawns on the host: a pixi nowhere on PATH is the
    # tool's own error, not an errno dressed as snakemake output.
    def _absent(path: str) -> str:
        msg = f"pixi not found: {path!r} is not on PATH (/nowhere/bin)"
        raise exec_tools.PixiNotFoundError(msg)

    monkeypatch.setattr(exec_tools, "resolve_pixi", _absent)

    result = await exec_tools.snakemake_impl(deps)

    assert result == {"error": "pixi not found: 'pixi' is not on PATH (/nowhere/bin)"}


async def test_snakemake_dry_run_merges_repeated_sticky_flags(
    deps: TurnDeps,
) -> None:
    rec = RecordingExecutor()
    deps.executor = rec

    await exec_tools.snakemake_impl(
        deps,
        targets=["all"],
        extra_args=[
            "--set-resources",
            "a:mem_mb=1",
            "--set-resources",
            "b:mem_mb=2",
            "--",
            "extra",
        ],
    )

    assert rec.calls[0]["argv"] == [
        "pixi",
        "run",
        "snakemake",
        "-n",
        "--set-resources",
        "a:mem_mb=1",
        "b:mem_mb=2",
        "--",
        "extra",
        "all",
    ]


@pytest.mark.parametrize(
    ("extra_args", "named"),
    [
        (["--unlock"], ["--unlock"]),
        (["--touch"], ["--touch"]),
        (["-n"], ["--dry-run"]),
        (["--profile", "p"], ["--profile", "compute backend"]),
        (["--configfile", "c.yaml"], ["--configfile", "run request"]),
        (["-e", "slurm"], ["--executor", "compute backend"]),
    ],
)
@pytest.mark.parametrize("execute", [False, True])
async def test_snakemake_refuses_listed_flag_before_any_side_effect(
    deps: TurnDeps,
    monkeypatch: pytest.MonkeyPatch,
    extra_args: list[str],
    named: list[str],
    *,
    execute: bool,
) -> None:
    rec = RecordingExecutor()
    deps.executor = rec
    dispatch = stub_service(monkeypatch, turn_actions, "start_session_run")

    result = await exec_tools.snakemake_impl(
        deps, extra_args=extra_args, execute=execute
    )

    for fragment in named:
        assert fragment in result["error"]
    assert rec.calls == []
    assert not dispatch.called


async def test_snakemake_dry_run_uses_dryrun_timeout_and_job_class(
    deps: TurnDeps,
) -> None:
    rec = RecordingExecutor()
    deps.executor = rec
    deps.exec_config.timeout = 42
    deps.exec_config.dryrun_timeout = 99

    await exec_tools.snakemake_impl(deps)

    assert rec.calls[0]["timeout"] == 99
    assert rec.calls[0]["job"] == "dryrun"
    assert rec.calls[0]["cwd"] == _project_path(deps)


async def test_snakemake_execute_dispatches_and_returns_reference(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = "11111111-2222-3333-4444-555555555555"
    dispatch = stub_service(
        monkeypatch,
        turn_actions,
        "start_session_run",
        returns=AgentRunCreatedResponse(
            run_id=uuid.UUID(run_id),
            status="queued",
            name="run-x",
            monitor_id=MONITOR_ID,
        ),
    )

    result = await exec_tools.snakemake_impl(
        deps,
        targets=["all"],
        configfile="config.yaml",
        extra_args=["-p"],
        execute=True,
    )

    assert dispatch.called
    assert dispatch.args[3] is deps.registry
    assert dispatch.kwargs == {
        "configfile": "config.yaml",
        "targets": ["all"],
        "snakemake_args": ["-p"],
        "pull": None,
        "backend": None,
    }
    assert {k: v for k, v in result.items() if k != "ref"} == {
        "run_id": run_id,
        "status": "queued",
        "name": "run-x",
        "monitor_id": str(MONITOR_ID),
    }
    assert deps.halt == f"monitor {MONITOR_ID} armed on run run-x"


async def test_snakemake_execute_surfaces_409_as_readable_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "start_session_run",
        raises=DomainError("Session has no project to run against", status_code=409),
    )

    result = await exec_tools.snakemake_impl(
        deps, configfile="config.yaml", execute=True
    )

    assert "error" in result
    assert "no project" in result["error"]
    assert "run_id" not in result


async def test_snakemake_execute_surfaces_an_unexpected_exception(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(monkeypatch, turn_actions, "start_session_run", raises=OSError("boom"))

    result = await exec_tools.snakemake_impl(
        deps, configfile="config.yaml", execute=True
    )

    assert result == {"error": "run failed: boom"}
    assert deps.halt is None


async def test_snakemake_execute_without_a_configfile_is_a_refusal(
    deps: TurnDeps,
) -> None:
    result = await exec_tools.snakemake_impl(deps, execute=True)

    assert "configfile" in result["error"]


BASE_RUN = uuid.UUID("0000000a-0000-0000-0000-000000000001")


async def test_list_networks_returns_the_services_listing_verbatim(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The tool is a thin passthrough: the service's `AgentNetworkListed` rows,
    `ref` computed on the schema, travel unchanged."""
    listing = stub_service(
        monkeypatch,
        workdir_actions,
        "list_networks",
        returns=[
            AgentNetworkListed(
                path="results/base.record", name="base", solved=True, run_id=BASE_RUN
            ),
            AgentNetworkListed(path='weird "x"%.record', name="weird", solved=False),
        ],
    )

    result = await project_tools.list_networks(run_context(deps))

    assert listing.called
    assert result == [
        {
            "path": "results/base.record",
            "name": "base",
            "solved": True,
            "run_id": str(BASE_RUN),
            "snapshots": None,
            "bus_carriers": [],
            "countries": [],
            "ref": ':network{id="results/base.record"}',
        },
        {
            "path": 'weird "x"%.record',
            "name": "weird",
            "solved": False,
            "run_id": None,
            "snapshots": None,
            "bus_carriers": [],
            "countries": [],
            "ref": ':network{id="weird %22x%22%25.record"}',
        },
    ]


async def test_list_networks_of_a_deleted_project_is_an_error(
    engine_db, deps: TurnDeps
) -> None:
    from pypsa_app.backend.models import Project

    engine_db.delete(engine_db.get(Project, deps.project_id))
    engine_db.commit()

    result = await project_tools.list_networks(run_context(deps))

    assert result == {"error": "Project not found"}


async def test_project_scoped_calls_after_the_user_is_disabled_are_refused(
    engine_db, deps: TurnDeps
) -> None:
    user = engine_db.get(User, deps.user_id)
    user.status = UserStatus.DISABLED
    engine_db.commit()

    not_ready = await workflow_not_ready(deps)

    assert not_ready == {
        "error": "Could not read the workflow status: Project not found"
    }


async def test_get_run_status_passes_through_fields(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = "11111111-2222-3333-4444-555555555555"
    view = stub_service(
        monkeypatch,
        turn_actions,
        "session_run_view",
        returns=_run_view(
            run_id,
            status="running",
            jobs_finished=2,
            total_job_count=10,
            failed_jobs=[
                {"snakemake_job_id": 4, "rule": "r", "traceback": "Traceback"}
            ],
        ),
    )

    result = await workdir.get_run_status_impl(deps, run_id)

    assert view.args[3] == uuid.UUID(run_id)
    assert view.kwargs == {"log_lines": 0}
    assert result["status"] == "running"
    assert result["jobs_finished"] == 2
    assert result["total_job_count"] == 10
    assert result["failed_jobs"][0]["snakemake_job_id"] == 4
    assert result["failed_jobs"][0]["traceback"] == "Traceback"


async def test_get_run_status_monitored_and_running_halts(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A monitored running run halts instead of reporting, the model would
    otherwise be tempted to poll it back itself next turn."""
    run_id = "11111111-2222-3333-4444-555555555555"
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id="mon-1",
                kind="run",
                subject_id=run_id,
                name="config.yaml",
                started_at=STARTED,
            )
        ]
    )
    _view(monkeypatch, status="RUNNING")

    await exec_tools.get_run_status_impl(deps, run_id)
    await exec_tools.get_run_status_impl(deps, run_id)

    assert deps.halt == "monitor mon-1 armed on run config.yaml"


def _view(monkeypatch: pytest.MonkeyPatch, **fields: object) -> Stub:
    """Serve `session_run_view` as the run of whichever id it is asked for."""
    stub = Stub()

    def serve(*args: object, **kwargs: object) -> AgentRunStatusResponse:
        stub.calls.append((args, kwargs))
        return _run_view(str(args[3]), **fields)

    monkeypatch.setattr(turn_actions, "session_run_view", serve)
    return stub


def _arm(deps: TurnDeps, *run_ids: str) -> None:
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id=f"mon-{i}",
                kind="run",
                subject_id=run_id,
                name=f"config-{i}.yaml",
                started_at="2026-01-01T00:00:00",
            )
            for i, run_id in enumerate(run_ids)
        ]
    )


async def test_get_run_status_first_watched_read_is_free_then_halts(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = "11111111-2222-3333-4444-555555555555"
    _arm(deps, run_id)
    _view(monkeypatch, status="RUNNING")

    first = await exec_tools.get_run_status_impl(deps, run_id)

    assert deps.halt is None
    assert first["hint"] == (
        "the run is still going; act on this now, a second read of it ends the turn"
    )

    await exec_tools.get_run_status_impl(deps, run_id)

    assert deps.halt == "monitor mon-0 armed on run config-0.yaml"


async def test_get_run_status_each_watched_run_gets_one_free_read(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = "11111111-2222-3333-4444-555555555555"
    b = "66666666-2222-3333-4444-555555555555"
    _arm(deps, a, b)
    _view(monkeypatch, status="RUNNING")

    await exec_tools.get_run_status_impl(deps, a)
    await exec_tools.get_run_status_impl(deps, b)

    assert deps.halt is None
    assert deps.run_reads == {a, b}


async def test_get_run_status_forwards_log_lines(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = "11111111-2222-3333-4444-555555555555"
    view = _view(monkeypatch, status="FAILED")

    await exec_tools.get_run_status_impl(deps, run_id, log_lines=40)

    assert view.kwargs == {"log_lines": 40}


async def test_get_run_status_noncanonical_id_still_matches_the_monitor(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The match keys off the run's own id, so a differently-cased id still halts."""
    run_id = "11111111-2222-3333-4444-555555555555"
    noncanonical = run_id.upper()
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id="mon-1",
                kind="run",
                subject_id=run_id,
                name="config.yaml",
                started_at=STARTED,
            )
        ]
    )
    _view(monkeypatch, status="RUNNING")

    await exec_tools.get_run_status_impl(deps, noncanonical)
    await exec_tools.get_run_status_impl(deps, noncanonical)

    assert deps.halt == "monitor mon-1 armed on run config.yaml"


async def test_get_run_status_unmonitored_and_running_hints_without_halting(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unmonitored running run stays reportable, but points at monitor()
    instead of a bare status the model might be tempted to poll. The body
    carries `error: null`, as the app's own run status does."""
    run_id = "11111111-2222-3333-4444-555555555555"
    _view(monkeypatch, status="RUNNING", error=None)

    result = await workdir.get_run_status_impl(deps, run_id)

    assert deps.halt is None
    assert result["hint"] == f"call monitor({run_id}) to be woken when it settles"


async def test_get_run_status_passive_never_halts_or_points_at_monitor(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A subagent's read of a monitored running run returns instead of halting,
    and its hint does not send it to monitor()."""
    run_id = "11111111-2222-3333-4444-555555555555"
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id="mon-1",
                kind="run",
                subject_id=run_id,
                name="config.yaml",
                started_at=STARTED,
            )
        ]
    )
    _view(monkeypatch, status="RUNNING")

    result = await exec_tools.get_run_status_impl(deps, run_id, passive=True)

    assert deps.halt is None
    assert "monitor" not in result["hint"]


async def test_get_run_status_terminal_neither_halts_nor_hints(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = "11111111-2222-3333-4444-555555555555"
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id="mon-1",
                kind="run",
                subject_id=run_id,
                name="config.yaml",
                started_at=STARTED,
            )
        ]
    )
    _view(monkeypatch, status="COMPLETED")

    result = await workdir.get_run_status_impl(deps, run_id)

    assert deps.halt is None
    assert "hint" not in result


async def test_get_run_status_surfaces_404_as_readable_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = "11111111-2222-3333-4444-555555555555"
    stub_service(
        monkeypatch,
        turn_actions,
        "session_run_view",
        raises=DomainError("Run not found.", status_code=404),
    )

    result = await workdir.get_run_status_impl(deps, run_id)

    assert "error" in result
    assert "not found" in result["error"].lower()


async def test_get_run_status_with_a_bad_run_id_is_an_error(deps: TurnDeps) -> None:
    result = await workdir.get_run_status_impl(deps, "not-a-uuid")

    assert "run_id" in result["error"]


# --- monitor -----------------------------------------------------------------


async def test_monitor_arms_the_subject_with_its_timeout_and_halts(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    subject = uuid.uuid4()
    arm = stub_service(
        monkeypatch,
        turn_actions,
        "arm_session_monitor",
        returns=_monitor(subject=subject),
    )

    result = await workdir.monitor_impl(deps, str(subject), timeout=600)

    assert arm.kwargs == {"subject_id": subject, "timeout": 600}
    assert result["id"] == str(MONITOR_ID)
    assert deps.halt == f"monitor {MONITOR_ID} armed on run config.yaml"


async def test_monitor_omits_timeout_by_default(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    subject = uuid.uuid4()
    arm = stub_service(
        monkeypatch,
        turn_actions,
        "arm_session_monitor",
        returns=_monitor("task", "some task", subject),
    )

    await workdir.monitor_impl(deps, str(subject))

    assert arm.kwargs == {"subject_id": subject, "timeout": None}


async def test_monitor_surfaces_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "arm_session_monitor",
        raises=DomainError("Run not found.", status_code=404),
    )

    result = await workdir.monitor_impl(deps, str(uuid.uuid4()))

    assert result == {"error": "Run not found."}
    assert deps.halt is None


async def test_monitor_with_a_bad_subject_id_is_an_error(deps: TurnDeps) -> None:
    result = await workdir.monitor_impl(deps, "unknown-1")

    assert "subject_id" in result["error"]
    assert deps.halt is None


async def test_clone_workflow_dispatches_and_returns_pending(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A successful dispatch keeps the turn alive, so the model carries on
    while the armed monitor waits on the background clone."""
    clone = stub_service(
        monkeypatch, turn_actions, "clone_session_workflow", returns=_cloned()
    )

    result = await workdir.clone_workflow_impl(deps, url="http://repo", ref="main")

    assert clone.kwargs == {"workflow": "http://repo", "ref": "main"}
    assert result == {
        "status": "pending",
        "task_id": "t1",
        "monitor_id": str(MONITOR_ID),
    }
    assert deps.halt is None
    assert "clone_workflow" in await tool_names(deps)
    assert deps.monitors is not None
    armed = deps.monitors.armed
    assert [(m.id, m.kind, m.name) for m in armed] == [
        (str(MONITOR_ID), "task", "workflow clone")
    ]


async def test_clone_dispatch_arms_the_checkout_gate_same_turn(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The monitor a dispatch arms is recorded on the turn, so a tool that
    needs the checkout halts on it in the same turn instead of telling the
    model to wait."""
    stub_service(monkeypatch, turn_actions, "clone_session_workflow", returns=_cloned())
    _workflow(monkeypatch, status="cloning")

    await workdir.clone_workflow_impl(deps, url="http://repo")
    result = await workflow_not_ready(deps)

    assert "error" in result
    assert deps.halt == f"monitor {MONITOR_ID} armed on task workflow clone"


async def test_clone_workflow_pending_hides_every_tool(deps: TurnDeps) -> None:
    """Once a tool that needs the checkout halts on the pending clone, the
    next model request carries no tools at all, not just clone_workflow
    itself."""
    deps.halt = f"monitor {MONITOR_ID} armed on task workflow clone"

    names = await tool_names(deps)

    assert names == set()


async def test_clone_workflow_repeat_reports_ready(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "clone_session_workflow",
        raises=WorkflowReadyError(),
    )

    result = await workdir.clone_workflow_impl(deps)

    assert result["status"] == "ready"
    assert "error" not in result
    assert deps.halt is None
    assert "clone_workflow" in await tool_names(deps)


async def test_clone_workflow_already_in_progress_halts_on_the_armed_monitor(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clone already running defers to workflow_not_ready,
    which halts on the armed clone monitor rather than surfacing a bare
    error the model might retry against."""
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id="mon-1",
                kind="task",
                subject_id="task-1",
                name="workflow clone",
                started_at=STARTED,
            )
        ]
    )
    stub_service(
        monkeypatch,
        turn_actions,
        "clone_session_workflow",
        raises=WorkflowNotReadyError(),
    )
    _workflow(monkeypatch, status="cloning")

    result = await workdir.clone_workflow_impl(deps, url="http://other")

    assert "error" in result
    assert result.get("status") != "ready"
    assert deps.halt == "monitor mon-1 armed on task workflow clone"


async def test_clone_workflow_already_in_progress_then_landed_says_retry(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A clone landing between the refusal and the follow-up read says to retry."""
    stub_service(
        monkeypatch,
        turn_actions,
        "clone_session_workflow",
        raises=WorkflowNotReadyError(),
    )
    _workflow(monkeypatch, status="ready")

    result = await workdir.clone_workflow_impl(deps, url="http://other")

    assert result == {"error": "workflow clone just landed, retry the call"}
    assert deps.halt is None


async def test_clone_workflow_surfaces_refusal(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "clone_session_workflow",
        raises=DomainError("a clone is already running", status_code=409),
    )

    result = await workdir.clone_workflow_impl(deps, url="bad")

    assert result == {"error": "a clone is already running"}


async def test_clone_workflow_422_returns_the_detail_as_an_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "clone_session_workflow",
        raises=DomainError("workflow must be an http(s) git URL", status_code=422),
    )

    result = await workdir.clone_workflow_impl(deps, url="bad")

    assert result == {"error": "workflow must be an http(s) git URL"}


async def test_clone_workflow_model_is_the_workflow(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = stub_service(
        monkeypatch, turn_actions, "clone_session_workflow", returns=_cloned()
    )

    result = await workdir.clone_workflow_impl(deps, model="pypsa-eur")

    assert clone.kwargs == {"workflow": "pypsa-eur", "ref": None}
    assert result == {
        "status": "pending",
        "task_id": "t1",
        "monitor_id": str(MONITOR_ID),
    }


async def test_clone_workflow_url_is_the_workflow(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = stub_service(
        monkeypatch, turn_actions, "clone_session_workflow", returns=_cloned()
    )

    result = await workdir.clone_workflow_impl(deps, url="http://repo", ref="main")

    assert clone.kwargs == {"workflow": "http://repo", "ref": "main"}
    assert result == {
        "status": "pending",
        "task_id": "t1",
        "monitor_id": str(MONITOR_ID),
    }


async def test_clone_workflow_model_and_url_both_set_errors_without_a_call(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = stub_service(monkeypatch, turn_actions, "clone_session_workflow")

    result = await workdir.clone_workflow_impl(
        deps, model="pypsa-eur", url="http://repo"
    )

    assert result == {"error": "pass model or url, not both"}
    assert not clone.called


async def test_clone_workflow_neither_set_clones_the_default_workflow(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = stub_service(
        monkeypatch, turn_actions, "clone_session_workflow", returns=_cloned()
    )

    result = await workdir.clone_workflow_impl(deps)

    assert clone.kwargs == {"workflow": None, "ref": None}
    assert result == {
        "status": "pending",
        "task_id": "t1",
        "monitor_id": str(MONITOR_ID),
    }


async def test_list_workflow_configs_returns_configs(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing = stub_service(
        monkeypatch,
        workdir_actions,
        "workflow_configs",
        returns=AgentWorkflowConfigsResponse(
            configs=["config.yaml", "config/test/config.validator.yaml"]
        ),
    )

    result = await workdir.list_workflow_configs_impl(deps)

    assert listing.called
    assert result == {"configs": ["config.yaml", "config/test/config.validator.yaml"]}


async def test_list_workflow_configs_409_names_the_armed_clone_monitor(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A not-ready refusal whose clone monitor is armed names it and halts,
    path-free."""
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id="mon-1",
                kind="task",
                subject_id="task-1",
                name="workflow clone",
                started_at=STARTED,
            )
        ]
    )
    stub_service(
        monkeypatch,
        workdir_actions,
        "workflow_configs",
        raises=WorkflowNotReadyError(),
    )
    _workflow(monkeypatch, status="cloning")

    result = await workdir.list_workflow_configs_impl(deps)

    assert result == {
        "error": (
            "workflow not ready: monitor mon-1 on the clone task is armed, "
            "the session resumes when it lands"
        )
    }
    assert str(_project_path(deps)) not in result["error"]
    assert deps.halt == "monitor mon-1 armed on task workflow clone"


async def test_list_workflow_configs_reports_the_failed_clones_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        workdir_actions,
        "workflow_configs",
        raises=WorkflowNotReadyError(),
    )
    _workflow(monkeypatch, status="failed", error="git clone timed out")

    result = await workdir.list_workflow_configs_impl(deps)

    assert result == {
        "error": (
            "workflow clone failed: git clone timed out. Call clone_workflow to retry."
        )
    }
    assert deps.halt is None


async def test_list_workflow_configs_suggests_clone_workflow_when_absent(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`absent` with no monitor armed has nothing to wait on yet."""
    stub_service(
        monkeypatch,
        workdir_actions,
        "workflow_configs",
        raises=WorkflowNotReadyError(),
    )
    _workflow(monkeypatch, status="absent")

    result = await workdir.list_workflow_configs_impl(deps)

    assert result == {"error": "workflow not ready, call clone_workflow first"}
    assert deps.halt is None


async def test_list_workflow_configs_visible_without_exec_config(
    deps: TurnDeps,
) -> None:
    """Like clone_workflow, this only calls the app's back channel, so it
    stays available with a project even when exec is off."""
    deps.exec_config = None

    names = await tool_names(deps)

    assert "list_workflow_configs" in names
    assert names & EXEC_TOOLS == set()


async def test_query_network_passes_the_sql_and_returns_rows(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = "results/base.record"
    query = stub_service(
        monkeypatch,
        workdir_actions,
        "query_network",
        returns=AgentNetworkQueryResponse(
            columns=["carrier", "p_nom"],
            rows=[["wind", 10.0]],
            row_count=1,
            truncated=False,
            views=["static_generators"],
        ),
    )

    result = await project_tools.query_network(
        run_context(deps), path, "SELECT carrier, p_nom FROM static_generators"
    )

    assert query.args[1:] == (path, "SELECT carrier, p_nom FROM static_generators")
    assert result["rows"] == [["wind", 10.0]]


async def test_query_network_422_is_retryable_naming_the_detail(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = "results/base.record"
    stub_service(
        monkeypatch,
        workdir_actions,
        "query_network",
        raises=DomainError(
            "only SELECT/WITH/DESCRIBE/SHOW statements allowed", status_code=422
        ),
    )

    with pytest.raises(ModelRetry, match="only SELECT"):
        await project_tools.query_network(
            run_context(deps), path, "DELETE FROM static_generators"
        )


async def test_query_network_404_is_retryable_naming_the_detail(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A network outside the project or whose record has gone from disk is
    retryable, not a turn-ending exception."""
    path = "results/base.record"
    stub_service(
        monkeypatch,
        workdir_actions,
        "query_network",
        raises=DomainError("Network not found", status_code=404),
    )

    with pytest.raises(ModelRetry, match="Network not found"):
        await project_tools.query_network(
            run_context(deps), path, "SELECT 1 FROM static_generators"
        )


async def test_query_network_unexpected_error_is_retryable(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = "results/base.record"
    stub_service(monkeypatch, workdir_actions, "query_network", raises=OSError("boom"))

    with pytest.raises(ModelRetry, match="query_network failed: boom"):
        await project_tools.query_network(
            run_context(deps), path, "SELECT 1 FROM static_generators"
        )


async def test_query_network_visible_with_project_regardless_of_exec(
    deps: TurnDeps,
) -> None:
    deps.exec_config = None

    names = await tool_names(deps)

    assert "query_network" in names


async def test_query_network_hidden_without_project(deps: TurnDeps) -> None:
    deps.project = None

    names = await tool_names(deps)

    assert "query_network" not in names


async def test_read_file_scope_allows_path_inside_prefix(deps: TurnDeps) -> None:
    _plant(deps, "results/output.txt", "ok")

    content = await workdir.read_file_impl(
        deps, "results/output.txt", scope=("results",)
    )

    assert content == "ok"


async def test_read_file_scope_refuses_path_outside_prefix(deps: TurnDeps) -> None:
    _plant(deps, "config/base.yaml", "co2: 0.1")

    with pytest.raises(
        ModelRetry,
        match=re.escape(
            "Path 'config/base.yaml' is outside this subagent's read scope "
            "(granted: results/)."
        ),
    ):
        await workdir.read_file_impl(deps, "config/base.yaml", scope=("results",))


async def test_file_tools_scope_prefix_equal_to_path_is_inside(
    deps: TurnDeps,
) -> None:
    """A path equal to the granted prefix itself (a file, not a dir) is inside."""
    _plant(deps, "notes", "content")

    content = await workdir.read_file_impl(deps, "notes", scope=("notes",))

    assert content == "content"


@pytest.mark.parametrize("bad_path", ["../escape.txt", "/etc/passwd"])
async def test_file_tools_scope_does_not_mask_escape_checks(
    deps: TurnDeps, bad_path: str
) -> None:
    """Escape rejection happens before scope is even considered."""
    with pytest.raises(ModelRetry) as exc_info:
        await workdir.read_file_impl(deps, bad_path, scope=("results",))
    assert "scope" not in str(exc_info.value)


async def test_read_file_scope_allows_trailing_slash_grant(deps: TurnDeps) -> None:
    """The trailing-slash form a subagent grant actually uses (e.g. the
    fixture config's `("results/",)`) grants the same access as the bare
    `"results"` prefix."""
    _plant(deps, "results/output.txt", "ok")

    content = await workdir.read_file_impl(
        deps, "results/output.txt", scope=("results/",)
    )

    assert content == "ok"


async def test_read_file_scope_refuses_sibling_near_miss(deps: TurnDeps) -> None:
    """A path sharing the prefix as a string but not as a path segment
    (`results-old/` against a `results` grant) stays refused."""
    _plant(deps, "results-old/output.txt", "ok")

    with pytest.raises(ModelRetry, match="outside this subagent's read scope"):
        await workdir.read_file_impl(deps, "results-old/output.txt", scope=("results",))


async def test_read_file_scope_refuses_a_symlink_escaping_the_prefix(
    deps: TurnDeps,
) -> None:
    """A symlink planted inside the granted prefix but resolving outside it
    is refused: `_safe_path` resolves the path before the scope check ever
    sees the pre-symlink one."""
    path = _project_path(deps)
    (path / "config").mkdir()
    (path / "config" / "base.yaml").write_text("co2: 0.1")
    (path / "results").mkdir()
    (path / "results" / "link").symlink_to(Path("../config/base.yaml"))

    with pytest.raises(ModelRetry, match="outside this subagent's read scope"):
        await workdir.read_file_impl(deps, "results/link", scope=("results",))


@pytest.mark.parametrize(
    "command",
    [
        "pixi run snakemake -call all",
        "snakemake --cores 2",
        "/usr/bin/snakemake -call all",
        "./snakemake all",
    ],
)
async def test_run_shell_tripwire_rejects_full_snakemake(
    deps: TurnDeps, command: str
) -> None:
    rec = RecordingExecutor()
    deps.executor = rec

    result = await exec_tools.run_shell_impl(deps, command)

    assert "error" in result
    assert "snakemake tool" in result["error"]
    assert rec.calls == []


@pytest.mark.parametrize(
    "command",
    [
        "snakemake -n",
        "snakemake --unlock",
        "/usr/bin/snakemake -n",
        "echo snakemake_wrapper",
        "cat my-snakemake-notes.txt",
    ],
)
async def test_run_shell_tripwire_allows(deps: TurnDeps, command: str) -> None:
    rec = RecordingExecutor()
    deps.executor = rec

    result = await exec_tools.run_shell_impl(deps, command)

    assert "error" not in result
    assert len(rec.calls) == 1
    assert rec.calls[0]["argv"] == ["/bin/sh", "-c", command]


EXEC_TOOLS = {
    "read_file",
}
# The one that shows from the first scoping turn: the checkout must be
# materialized and readable before anything else happens.
WORKSPACE_TOOLS = {"read_file"}


async def test_exec_tools_hidden_without_exec_config(deps: TurnDeps) -> None:
    deps.exec_config = None

    names = await tool_names(deps)

    assert names & EXEC_TOOLS == set()
    # clone_workflow only queues an app-owned clone, so it stays available
    # with a project even when exec is off.
    assert "clone_workflow" in names
    assert "list_networks" in names
    # The report tools need neither a project nor the exec config.
    assert "edit_report" in names


async def test_exec_tools_hidden_without_project(deps: TurnDeps) -> None:
    deps.project = None

    names = await tool_names(deps)

    assert names & EXEC_TOOLS == set()
    assert "clone_workflow" not in names
    assert {"list_networks", "load_skill"} <= names
    assert "edit_report" in names


async def test_exec_tools_exposed_with_exec_config_and_project(deps: TurnDeps) -> None:
    names = await tool_names(deps, skills={"study"})

    assert EXEC_TOOLS <= names
    assert "clone_workflow" in names


async def test_only_the_workspace_tools_show_before_post_oracle(
    deps: TurnDeps,
) -> None:
    assert deps.project is not None
    deps.project.stage = "scoping"

    names = await tool_names(deps)

    assert WORKSPACE_TOOLS <= names
    assert (names & EXEC_TOOLS) == WORKSPACE_TOOLS


async def test_run_status_is_never_a_main_agent_tool(deps: TurnDeps) -> None:
    """The resume turn is the signal; nothing to poll."""
    assert "get_run_status" not in await tool_names(deps)


async def test_the_shell_editors_and_dispatcher_are_never_main_agent_tools(
    deps: TurnDeps,
) -> None:
    """The diagnostician runs them; the consultant only dispatches it."""
    names = await tool_names(deps)

    assert names.isdisjoint(
        {"run_python", "run_shell", "snakemake", "write_file", "edit_file"}
    )


async def test_instructions_mention_the_project(deps: TurnDeps) -> None:
    model = TestModel(call_tools=[], custom_output_text="ok")
    result = await tools.agent.run("hi", deps=deps, model=model)

    instructions = result.all_messages()[0].instructions or ""
    assert str(_project_path(deps)) in instructions
    assert "read-only to every tool" in instructions
    # create_workspace was replaced by clone_workflow; the wording must
    # never regress to naming the tool that no longer exists.
    assert "create_workspace" not in instructions


async def test_project_instructions_without_exec_config(deps: TurnDeps) -> None:
    """A project without an exec config still hears the workdir and clone
    guidance, since clone_workflow only queues an app-owned clone."""
    deps.exec_config = None

    instructions = compose(deps)

    assert str(_project_path(deps)) in instructions
    assert "clone_workflow" in instructions


async def test_project_instructions_empty_without_project(deps: TurnDeps) -> None:
    deps.project = None

    instructions = compose(deps)

    assert "This session works in" not in instructions


async def test_tools_require_a_project(deps: TurnDeps) -> None:
    deps.project = None
    for call in (
        workdir.run_python_impl(deps, "print(1)"),
        exec_tools.run_shell_impl(deps, "ls"),
        workdir.read_file_impl(deps, "a.txt"),
        _write_chart(deps, f"{CHARTS}a.json", "x"),
    ):
        with pytest.raises(ModelRetry, match="no project"):
            await call


async def test_workflow_status_shows_with_a_project_only(deps: TurnDeps) -> None:
    """Like clone_workflow, it only reads app state, so exec off is no bar."""
    deps.exec_config = None
    assert "workflow_status" in await tool_names(deps)

    deps.project = None
    assert "workflow_status" not in await tool_names(deps)


async def test_workflow_status_relays_a_failed_clone(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        workdir,
        "workflow_status",
        returns=WorkflowStatusResponse(
            status="failed",
            workflow_url=None,
            error="fatal: could not read Username for 'https://github.com'",
        ),
    )

    result = await workdir.workflow_status_impl(deps)

    assert result == {
        "status": "failed",
        "error": "fatal: could not read Username for 'https://github.com'",
    }


async def test_workflow_status_reports_ready_without_an_error_key(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        workdir,
        "workflow_status",
        returns=WorkflowStatusResponse(
            status="ready", workflow_url="http://repo", error=None
        ),
    )

    assert await workdir.workflow_status_impl(deps) == {"status": "ready"}


def test_project_instructions_branch_on_the_workflow_state(tmp_path: Path) -> None:
    """A failed clone is relayed with its reason and never retried on the
    model's own; a cloning one is checked, not re-queued; a ready one needs
    no clone talk at all; an absent one asks for the clone."""
    root = tmp_path / "wd"

    failed = project_instructions_text(
        root, None, "failed", "fatal: could not read Username"
    )
    assert "fatal: could not read Username" in failed
    assert "do not retry" in failed
    assert "call clone_workflow to clone" not in failed

    cloning = project_instructions_text(root, "http://repo", "cloning")
    assert "workflow_status" in cloning
    assert "Do not call clone_workflow" in cloning

    ready = project_instructions_text(root, "http://repo", "ready")
    assert "checkout of http://repo" in ready
    assert "clone_workflow" not in ready
    assert "workflow_status" not in ready

    absent = project_instructions_text(root, None)
    assert "call clone_workflow" in absent


async def test_instructions_carry_the_failed_clone_reason(deps: TurnDeps) -> None:
    assert deps.project is not None
    deps.project.workflow_status = "failed"
    deps.project.workflow_error = "fatal: could not read Username"

    instructions = compose(deps)

    assert "fatal: could not read Username" in instructions


async def test_read_file_refuses_a_symlink_planted_at_the_resolved_path(
    deps: TurnDeps, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A symlink swapped in after the path check must be refused by the
    open itself, not read through."""
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    root = _project_path(deps)
    (root / "data.txt").symlink_to(outside)
    # simulate the race: the path check saw a regular file at this path
    monkeypatch.setattr(workdir, "_safe_path", lambda _root, p: root / p)

    with pytest.raises(ModelRetry, match="Could not read"):
        await workdir.read_file_impl(deps, "data.txt")


async def test_exec_read_file_refuses_a_symlink_swapped_in_after_the_check(
    deps: TurnDeps, tmp_path: Path, monkeypatch
) -> None:
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    root = _project_path(deps)
    (root / "data2.txt").symlink_to(outside)
    # simulate the race: the path check saw a regular file at this path
    monkeypatch.setattr(exec_tools, "_safe_read_path", lambda _root, p: root / p)

    with pytest.raises(ModelRetry, match="Could not read"):
        await exec_tools.read_file_impl(deps, "data2.txt")


async def test_cancel_run_returns_the_body_and_never_halts(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = "11111111-2222-3333-4444-555555555555"
    cancel = stub_service(
        monkeypatch,
        turn_actions,
        "cancel_session_run_action",
        returns=AgentRunCancelResponse(
            run_id=uuid.UUID(run_id),
            status="CANCELLED",
            cancelled=True,
            cancelling=False,
        ),
    )

    result = await exec_tools.cancel_run_impl(deps, run_id)

    assert cancel.args[3] == uuid.UUID(run_id)
    assert result["cancelled"] is True
    assert deps.halt is None


async def test_cancel_run_refusal_comes_back_as_an_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id = "11111111-2222-3333-4444-555555555555"
    stub_service(
        monkeypatch,
        turn_actions,
        "cancel_session_run_action",
        raises=DomainError("not yours", status_code=403),
    )

    result = await exec_tools.cancel_run_impl(deps, run_id)

    assert result == {"error": "not yours"}
    assert deps.halt is None


async def test_clone_workflow_forwards_an_arbitrary_model_id(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    clone = stub_service(
        monkeypatch, turn_actions, "clone_session_workflow", returns=_cloned()
    )

    await workdir.clone_workflow_impl(deps, model="pypsa-brand-new")

    assert clone.kwargs == {"workflow": "pypsa-brand-new", "ref": None}
