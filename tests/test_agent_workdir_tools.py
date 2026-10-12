"""Exec tools run and edit inside the session's project directory."""

import json
import re
from pathlib import Path

import httpx
import pytest
import respx
from pydantic_ai import ModelRetry
from pydantic_ai.models.test import TestModel

from agent import exec_tools, project_tools, tools, workdir
from agent.back_channel import workflow_not_ready
from agent.figure_tools import attach_figure_impl
from agent.prompt import compose, project_instructions_text
from agent.tools import TurnDeps
from agent_contract.errors import ErrorCode
from agent_contract.schemas import (
    ArmedMonitor,
    ExecConfig,
    MonitorContext,
    ProjectDirInfo,
)
from runner.percall.executor import (
    ExecResult,
    LocalExecutor,
    VmBusyError,
    WriteRefusedError,
)
from tests.helpers.agent import run_context, tool_names
from tests.helpers.back_channel import refusal

PROJECT_ID = "11111111-1111-1111-1111-111111111111"
QUERY_BACKCHANNEL = "http://app:8000/api/v1/agent/networks/query"
NETWORKS_BACKCHANNEL = "http://app:8000/api/v1/agent/networks"
RUNS_BACKCHANNEL = "http://app:8000/api/v1/agent/runs"
WORKFLOW_BACKCHANNEL = "http://app:8000/api/v1/agent/workflow"
WORKFLOW_STATUS_BACKCHANNEL = f"http://app:8000/api/v1/projects/{PROJECT_ID}/workflow"
WORKFLOW_CONFIGS_BACKCHANNEL = "http://app:8000/api/v1/agent/workflow-configs"
MONITORS_BACKCHANNEL = "http://app:8000/api/v1/agent/monitors"

LIVE_RUN_BACKCHANNEL = "http://app:8000/api/v1/agent/workdir/live-run"
IDLE = {"run_id": None, "status": None, "name": None, "cancellable": False}
LIVE_ID = "22222222-2222-2222-2222-222222222222"


@pytest.fixture(autouse=True)
def live_route():
    """Every test starts with no live run, so the write guard passes."""
    with respx.mock(assert_all_called=False) as router:
        router.get(LIVE_RUN_BACKCHANNEL).mock(
            return_value=httpx.Response(200, json=IDLE)
        )
        yield router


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
async def deps(exec_config: ExecConfig, project: ProjectDirInfo):
    async with httpx.AsyncClient() as http:
        yield TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            exec_config=exec_config,
            project=project,
            executor=LocalExecutor(),
        )


def _project_path(deps: TurnDeps) -> Path:
    return Path(deps.project.workdir)


def _missing_project_deps(exec_config: ExecConfig, tmp_path: Path) -> TurnDeps:
    missing = ProjectDirInfo(
        project_id=PROJECT_ID,
        workflow_url="http://repo",
        workdir=str(tmp_path / "projects" / "missing"),
    )
    return TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=httpx.AsyncClient(),
        exec_config=exec_config,
        project=missing,
        executor=LocalExecutor(),
    )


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

    result = await workdir.run_shell_impl(deps, "ls")

    assert result["exit_code"] == 0
    assert "config.yaml" in result["stdout"]


async def test_file_round_trip_and_parent_dirs(deps: TurnDeps) -> None:
    path = _project_path(deps)

    written = await workdir.write_file_impl(deps, "sub/dir/note.txt", "hello")

    assert written["bytes_written"] == 5
    assert (path / "sub/dir/note.txt").read_text() == "hello"
    assert await workdir.read_file_impl(deps, "sub/dir/note.txt") == "hello"


async def test_read_file_caps_content(deps: TurnDeps) -> None:
    deps.exec_config.output_cap = 10
    await workdir.write_file_impl(deps, "big.txt", "y" * 100)

    content = await workdir.read_file_impl(deps, "big.txt")

    assert content.startswith("y" * 10)
    assert content.endswith("...[truncated]")


@pytest.mark.parametrize("bad_path", ["../escape.txt", "/etc/passwd"])
async def test_file_tools_reject_escapes(deps: TurnDeps, bad_path: str) -> None:
    with pytest.raises(ModelRetry):
        await workdir.read_file_impl(deps, bad_path)
    with pytest.raises(ModelRetry):
        await workdir.write_file_impl(deps, bad_path, "x")


async def test_file_tools_reject_symlink_escape(deps: TurnDeps, tmp_path: Path) -> None:
    path = _project_path(deps)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (path / "link.txt").symlink_to(outside)

    with pytest.raises(ModelRetry):
        await workdir.read_file_impl(deps, "link.txt")
    with pytest.raises(ModelRetry):
        await workdir.write_file_impl(deps, "link.txt", "overwritten")
    assert outside.read_text() == "secret"


@pytest.mark.parametrize(
    "dot_path", [".git/config", ".pypsa-app/project.json", "config/.hidden"]
)
async def test_write_tools_refuse_dot_prefixed_paths(
    deps: TurnDeps, dot_path: str
) -> None:
    target = _project_path(deps) / dot_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("original")

    with pytest.raises(ModelRetry, match="dot-prefixed"):
        await workdir.write_file_impl(deps, dot_path, "planted")
    with pytest.raises(ModelRetry, match="dot-prefixed"):
        await workdir.edit_file_impl(deps, dot_path, "original", "planted")
    assert target.read_text() == "original"


async def test_write_tools_refuse_a_symlink_into_git(deps: TurnDeps) -> None:
    path = _project_path(deps)
    git_config = path / ".git" / "config"
    git_config.parent.mkdir()
    git_config.write_text("[core]\n")
    (path / "settings.yaml").symlink_to(git_config)
    (path / "cfg").symlink_to(path / ".git")

    for link_path in ("settings.yaml", "cfg/config"):
        with pytest.raises(ModelRetry, match="dot-prefixed"):
            await workdir.write_file_impl(deps, link_path, "planted")
        with pytest.raises(ModelRetry, match="dot-prefixed"):
            await workdir.edit_file_impl(deps, link_path, "[core]", "planted")
    assert git_config.read_text() == "[core]\n"


async def test_write_tools_follow_a_visible_symlink_to_its_target(
    deps: TurnDeps,
) -> None:
    path = _project_path(deps)
    (path / "real.yaml").write_text("original")
    (path / "alias.yaml").symlink_to(path / "real.yaml")

    await workdir.write_file_impl(deps, "alias.yaml", "new value")
    await workdir.edit_file_impl(deps, "alias.yaml", "new", "edited")

    assert (path / "alias.yaml").is_symlink()
    assert (path / "real.yaml").read_text() == "edited value"


async def test_write_file_accepts_a_dotdot_that_stays_visible(deps: TurnDeps) -> None:
    await workdir.write_file_impl(deps, "config/../note.txt", "ok")

    assert (_project_path(deps) / "note.txt").read_text() == "ok"


async def test_write_file_nests_and_read_file_still_reads_dot_paths(
    deps: TurnDeps,
) -> None:
    path = _project_path(deps)
    (path / ".snakemake" / "log").mkdir(parents=True)
    (path / ".snakemake" / "log" / "run.log").write_text("hello")
    (path / ".pypsa-app").mkdir()
    (path / ".pypsa-app" / "project.json").write_text('{"id": "p"}')

    await workdir.write_file_impl(deps, "config/sub/file.yaml", "a: 1")

    assert (path / "config/sub/file.yaml").read_text() == "a: 1"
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
    """Records every run call and returns a canned success result."""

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
        readonly_paths=(),
        stage=None,
        workdir_readonly=False,
        writable_paths=(),
    ):
        self.calls.append(
            {
                "argv": argv,
                "cwd": cwd,
                "timeout": timeout,
                "output_cap": output_cap,
                "job": job,
                "stage": dict(stage or {}),
                "workdir_readonly": workdir_readonly,
            }
        )
        return ExecResult(
            stdout="dry run", stderr="", exit_code=0, truncated=False, timed_out=False
        )


class BusyExecutor:
    """Always raises VmBusyError, simulating admission exhaustion."""

    async def run(
        self,
        argv,
        cwd,
        timeout,  # noqa: ASYNC109 matches the Executor protocol
        output_cap,
        *,
        job="tool",
        readonly_paths=(),
        stage=None,
        workdir_readonly=False,
        writable_paths=(),
    ):
        raise VmBusyError("no VM slot available, try again shortly")


async def test_run_shell_idle_passes_a_writable_workdir(deps: TurnDeps) -> None:
    recorder = RecordingExecutor()
    deps.executor = recorder

    await exec_tools.run_shell_impl(deps, "ls")

    assert recorder.calls[0]["workdir_readonly"] is False


async def test_run_shell_while_live_passes_a_read_only_workdir(
    deps: TurnDeps, live_route
) -> None:
    live_route.get(LIVE_RUN_BACKCHANNEL).mock(return_value=_live(cancellable=True))
    recorder = RecordingExecutor()
    deps.executor = recorder

    await exec_tools.run_shell_impl(deps, "ls")

    assert recorder.calls[0]["workdir_readonly"] is True


async def test_dry_run_while_live_passes_a_read_only_workdir(
    deps: TurnDeps, live_route
) -> None:
    live_route.get(LIVE_RUN_BACKCHANNEL).mock(return_value=_live(cancellable=True))
    recorder = RecordingExecutor()
    deps.executor = recorder

    await exec_tools.snakemake_impl(deps)

    assert recorder.calls[0]["job"] == "dryrun"
    assert recorder.calls[0]["workdir_readonly"] is True


async def test_run_shell_reports_a_live_run_lookup_failure_as_an_error(
    deps: TurnDeps, live_route
) -> None:
    live_route.get(LIVE_RUN_BACKCHANNEL).mock(
        return_value=httpx.Response(500, json={"detail": "boom"})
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

    result = await workdir.run_shell_impl(deps, "ls")

    assert result == {"error": "no VM slot available, try again shortly"}


async def test_snakemake_dry_run_reports_executor_error_as_error_dict(
    deps: TurnDeps,
) -> None:
    deps.executor = BusyExecutor()

    result = await workdir.snakemake_impl(deps, configfile="config.yaml")

    assert result == {"error": "no VM slot available, try again shortly"}


async def test_snakemake_dry_run_builds_argv_with_n_first(deps: TurnDeps) -> None:
    rec = RecordingExecutor()
    deps.executor = rec

    result = await workdir.snakemake_impl(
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

    await workdir.snakemake_impl(deps, extra_args=["--forceall", "--cores", "8"])

    argv = rec.calls[0]["argv"]
    assert argv[:4] == ["pixi", "run", "snakemake", "-n"]
    assert argv == ["pixi", "run", "snakemake", "-n", "--forceall", "--cores", "8"]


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
    deps: TurnDeps, extra_args: list[str], named: list[str], *, execute: bool
) -> None:
    rec = RecordingExecutor()
    deps.executor = rec
    with respx.mock(assert_all_called=False) as router:
        route = router.post(RUNS_BACKCHANNEL)

        result = await exec_tools.snakemake_impl(
            deps, extra_args=extra_args, execute=execute
        )

    for fragment in named:
        assert fragment in result["error"]
    assert rec.calls == []
    assert not route.called


async def test_snakemake_dry_run_uses_dryrun_timeout_and_job_class(
    deps: TurnDeps,
) -> None:
    rec = RecordingExecutor()
    deps.executor = rec
    deps.exec_config.timeout = 42
    deps.exec_config.dryrun_timeout = 99

    await workdir.snakemake_impl(deps)

    assert rec.calls[0]["timeout"] == 99
    assert rec.calls[0]["job"] == "dryrun"
    assert rec.calls[0]["cwd"] == _project_path(deps)


@respx.mock
async def test_snakemake_execute_dispatches_and_returns_reference(
    deps: TurnDeps,
) -> None:
    run_id = "11111111-2222-3333-4444-555555555555"
    route = respx.post(RUNS_BACKCHANNEL).mock(
        return_value=httpx.Response(
            201,
            json={
                "run_id": run_id,
                "status": "queued",
                "name": "run-x",
                "monitor_id": "mon-1",
            },
        )
    )

    result = await workdir.snakemake_impl(
        deps,
        targets=["all"],
        configfile="config.yaml",
        extra_args=["-p"],
        execute=True,
    )

    assert route.called
    body = json.loads(route.calls[0].request.content)
    assert body == {
        "configfile": "config.yaml",
        "targets": ["all"],
        "snakemake_args": ["-p"],
        "backend": None,
    }
    assert result == {
        "run_id": run_id,
        "status": "queued",
        "name": "run-x",
        "monitor_id": "mon-1",
    }
    assert deps.halt == "monitor mon-1 armed on run run-x"


@respx.mock
async def test_snakemake_execute_surfaces_409_as_readable_error(
    deps: TurnDeps,
) -> None:
    respx.post(RUNS_BACKCHANNEL).mock(
        return_value=httpx.Response(
            409, json={"detail": "Session has no project to run against"}
        )
    )

    result = await workdir.snakemake_impl(deps, configfile="config.yaml", execute=True)

    assert "error" in result
    assert "no project" in result["error"]
    assert "run_id" not in result


@respx.mock
async def test_snakemake_execute_surfaces_transport_error(deps: TurnDeps) -> None:
    respx.post(RUNS_BACKCHANNEL).mock(side_effect=httpx.ConnectError("boom"))

    result = await workdir.snakemake_impl(deps, configfile="config.yaml", execute=True)

    assert "error" in result


@respx.mock
async def test_list_networks_returns_the_back_channels_listing_verbatim(
    deps: TurnDeps,
) -> None:
    """The tool is a thin passthrough: the app's `AgentNetworkListed` rows,
    `ref` already computed server-side, travel unchanged."""
    payload = [
        {
            "path": "results/base.record",
            "name": "base",
            "solved": True,
            "run_id": "r1",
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
    route = respx.get(NETWORKS_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json=payload)
    )

    result = await project_tools.list_networks(run_context(deps))

    assert route.called
    assert result == payload


async def test_project_scoped_tools_without_a_project_return_an_error(
    deps: TurnDeps,
) -> None:
    deps.project = None

    not_ready = await workflow_not_ready(deps)

    assert "no project on this turn" in not_ready["error"]


@respx.mock
async def test_get_run_status_passes_through_fields(deps: TurnDeps) -> None:
    run_id = "11111111-2222-3333-4444-555555555555"
    respx.get(f"{RUNS_BACKCHANNEL}/{run_id}").mock(
        return_value=httpx.Response(
            200,
            json={
                "run_id": run_id,
                "status": "running",
                "exit_code": None,
                "jobs_finished": 2,
                "total_job_count": 10,
                "completed_at": None,
                "failed_jobs": [{"snakemake_job_id": 4, "traceback": "Traceback"}],
            },
        )
    )

    result = await workdir.get_run_status_impl(deps, run_id)

    assert result["status"] == "running"
    assert result["jobs_finished"] == 2
    assert result["total_job_count"] == 10
    assert result["failed_jobs"] == [{"snakemake_job_id": 4, "traceback": "Traceback"}]


@respx.mock
async def test_get_run_status_monitored_and_running_halts(deps: TurnDeps) -> None:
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
                started_at="2026-01-01T00:00:00",
            )
        ]
    )
    respx.get(f"{RUNS_BACKCHANNEL}/{run_id}").mock(
        return_value=httpx.Response(200, json={"run_id": run_id, "status": "RUNNING"})
    )

    await exec_tools.get_run_status_impl(deps, run_id)
    await exec_tools.get_run_status_impl(deps, run_id)

    assert deps.halt == "monitor mon-1 armed on run config.yaml"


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


@respx.mock
async def test_get_run_status_first_watched_read_is_free_then_halts(
    deps: TurnDeps,
) -> None:
    run_id = "11111111-2222-3333-4444-555555555555"
    _arm(deps, run_id)
    respx.get(f"{RUNS_BACKCHANNEL}/{run_id}").mock(
        return_value=httpx.Response(200, json={"run_id": run_id, "status": "RUNNING"})
    )

    first = await exec_tools.get_run_status_impl(deps, run_id)

    assert deps.halt is None
    assert first["hint"] == (
        "the run is still going; act on this now, a second read of it ends the turn"
    )

    await exec_tools.get_run_status_impl(deps, run_id)

    assert deps.halt == "monitor mon-0 armed on run config-0.yaml"


@respx.mock
async def test_get_run_status_each_watched_run_gets_one_free_read(
    deps: TurnDeps,
) -> None:
    a = "11111111-2222-3333-4444-555555555555"
    b = "66666666-2222-3333-4444-555555555555"
    _arm(deps, a, b)
    for run_id in (a, b):
        respx.get(f"{RUNS_BACKCHANNEL}/{run_id}").mock(
            return_value=httpx.Response(
                200, json={"run_id": run_id, "status": "RUNNING"}
            )
        )

    await exec_tools.get_run_status_impl(deps, a)
    await exec_tools.get_run_status_impl(deps, b)

    assert deps.halt is None
    assert deps.run_reads == {a, b}


@respx.mock
async def test_get_run_status_forwards_log_lines(deps: TurnDeps) -> None:
    run_id = "11111111-2222-3333-4444-555555555555"
    route = respx.get(f"{RUNS_BACKCHANNEL}/{run_id}").mock(
        return_value=httpx.Response(200, json={"run_id": run_id, "status": "FAILED"})
    )

    await exec_tools.get_run_status_impl(deps, run_id, log_lines=40)

    assert route.calls.last.request.url.params["log_lines"] == "40"


@respx.mock
async def test_get_run_status_noncanonical_id_still_matches_the_monitor(
    deps: TurnDeps,
) -> None:
    """The match keys off the body's own run_id, not the id the model passed
    in, so a differently-cased id still halts on the armed monitor."""
    run_id = "11111111-2222-3333-4444-555555555555"
    noncanonical = run_id.upper()
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id="mon-1",
                kind="run",
                subject_id=run_id,
                name="config.yaml",
                started_at="2026-01-01T00:00:00",
            )
        ]
    )
    respx.get(f"{RUNS_BACKCHANNEL}/{noncanonical}").mock(
        return_value=httpx.Response(200, json={"run_id": run_id, "status": "RUNNING"})
    )

    await exec_tools.get_run_status_impl(deps, noncanonical)
    await exec_tools.get_run_status_impl(deps, noncanonical)

    assert deps.halt == "monitor mon-1 armed on run config.yaml"


@respx.mock
async def test_get_run_status_unmonitored_and_running_hints_without_halting(
    deps: TurnDeps,
) -> None:
    """An unmonitored running run stays reportable, but points at monitor()
    instead of a bare status the model might be tempted to poll. The body
    carries `error: null`, as the app's own run status does."""
    run_id = "11111111-2222-3333-4444-555555555555"
    respx.get(f"{RUNS_BACKCHANNEL}/{run_id}").mock(
        return_value=httpx.Response(
            200, json={"run_id": run_id, "status": "RUNNING", "error": None}
        )
    )

    result = await workdir.get_run_status_impl(deps, run_id)

    assert deps.halt is None
    assert result["hint"] == f"call monitor({run_id}) to be woken when it settles"


@respx.mock
async def test_get_run_status_passive_never_halts_or_points_at_monitor(
    deps: TurnDeps,
) -> None:
    """A subagent's read of a monitored running run returns instead of halting,
    and its hint does not send it to monitor()."""
    run_id = "11111111-2222-3333-4444-555555555555"
    armed = [
        ArmedMonitor(
            id="mon-1",
            kind="run",
            subject_id=run_id,
            name="config.yaml",
            started_at="2026-01-01T00:00:00",
        )
    ]
    deps.monitors = MonitorContext(armed=list(armed))
    respx.get(f"{RUNS_BACKCHANNEL}/{run_id}").mock(
        return_value=httpx.Response(200, json={"run_id": run_id, "status": "RUNNING"})
    )

    result = await exec_tools.get_run_status_impl(deps, run_id, passive=True)

    assert deps.halt is None
    assert "monitor" not in result["hint"]


@respx.mock
async def test_get_run_status_terminal_neither_halts_nor_hints(
    deps: TurnDeps,
) -> None:
    run_id = "11111111-2222-3333-4444-555555555555"
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id="mon-1",
                kind="run",
                subject_id=run_id,
                name="config.yaml",
                started_at="2026-01-01T00:00:00",
            )
        ]
    )
    respx.get(f"{RUNS_BACKCHANNEL}/{run_id}").mock(
        return_value=httpx.Response(200, json={"run_id": run_id, "status": "COMPLETED"})
    )

    result = await workdir.get_run_status_impl(deps, run_id)

    assert deps.halt is None
    assert "hint" not in result


@respx.mock
async def test_get_run_status_surfaces_404_as_readable_error(deps: TurnDeps) -> None:
    run_id = "11111111-2222-3333-4444-555555555555"
    respx.get(f"{RUNS_BACKCHANNEL}/{run_id}").mock(
        return_value=refusal(404, "Run not found.")
    )

    result = await workdir.get_run_status_impl(deps, run_id)

    assert "error" in result
    assert "not found" in result["error"].lower()


# --- monitor -----------------------------------------------------------------


@respx.mock
async def test_monitor_posts_subject_and_timeout_and_halts(deps: TurnDeps) -> None:
    route = respx.post(MONITORS_BACKCHANNEL).mock(
        return_value=httpx.Response(
            201,
            json={
                "id": "mon-1",
                "kind": "run",
                "subject_id": "run-1",
                "name": "config.yaml",
                "state": "armed",
                "started_at": "2026-01-01T00:00:00",
                "run_status": "RUNNING",
            },
        )
    )

    result = await workdir.monitor_impl(deps, "run-1", timeout=600)

    assert route.called
    assert json.loads(route.calls[0].request.content) == {
        "subject_id": "run-1",
        "timeout": 600,
    }
    assert result["id"] == "mon-1"
    assert deps.halt == "monitor mon-1 armed on run config.yaml"


@respx.mock
async def test_monitor_omits_timeout_by_default(deps: TurnDeps) -> None:
    route = respx.post(MONITORS_BACKCHANNEL).mock(
        return_value=httpx.Response(
            201,
            json={
                "id": "mon-2",
                "kind": "task",
                "subject_id": "task-1",
                "name": "some task",
                "state": "armed",
                "started_at": "2026-01-01T00:00:00",
                "run_status": None,
            },
        )
    )

    await workdir.monitor_impl(deps, "task-1")

    assert json.loads(route.calls[0].request.content) == {
        "subject_id": "task-1",
        "timeout": None,
    }


@respx.mock
async def test_monitor_surfaces_error(deps: TurnDeps) -> None:
    respx.post(MONITORS_BACKCHANNEL).mock(return_value=refusal(404, "Run not found."))

    result = await workdir.monitor_impl(deps, "unknown-1")

    assert "error" in result
    assert deps.halt is None


@respx.mock
async def test_clone_workflow_dispatches_and_returns_pending(deps: TurnDeps) -> None:
    """A successful dispatch keeps the turn alive, so the model carries on
    while the armed monitor waits on the background clone."""
    route = respx.post(WORKFLOW_BACKCHANNEL).mock(
        return_value=httpx.Response(
            200, json={"status": "pending", "task_id": "t1", "monitor_id": "mon-1"}
        )
    )

    result = await workdir.clone_workflow_impl(deps, url="http://repo", ref="main")

    assert route.called
    body = json.loads(route.calls[0].request.content)
    assert body == {"workflow": "http://repo", "ref": "main"}
    assert result == {"status": "pending", "task_id": "t1", "monitor_id": "mon-1"}
    assert deps.halt is None
    assert "clone_workflow" in await tool_names(deps)
    assert deps.monitors is not None
    armed = deps.monitors.armed
    assert [(m.id, m.kind, m.name) for m in armed] == [
        ("mon-1", "task", "workflow clone")
    ]


@respx.mock
async def test_clone_dispatch_arms_the_checkout_gate_same_turn(deps: TurnDeps) -> None:
    """The monitor a dispatch arms is recorded on the turn, so a tool that
    needs the checkout halts on it in the same turn instead of telling the
    model to wait."""
    respx.post(WORKFLOW_BACKCHANNEL).mock(
        return_value=httpx.Response(
            200, json={"status": "pending", "task_id": "t1", "monitor_id": "mon-1"}
        )
    )
    respx.get(WORKFLOW_STATUS_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json={"status": "cloning"})
    )

    await workdir.clone_workflow_impl(deps, url="http://repo")
    result = await workflow_not_ready(deps)

    assert "error" in result
    assert deps.halt == "monitor mon-1 armed on task workflow clone"


async def test_clone_workflow_pending_hides_every_tool(deps: TurnDeps) -> None:
    """Once a tool that needs the checkout halts on the pending clone, the
    next model request carries no tools at all, not just clone_workflow
    itself."""
    deps.halt = "monitor mon-1 armed on task workflow clone"

    names = await tool_names(deps)

    assert names == set()


@respx.mock
async def test_clone_workflow_repeat_reports_ready(deps: TurnDeps) -> None:
    respx.post(WORKFLOW_BACKCHANNEL).mock(
        return_value=refusal(409, code=ErrorCode.WORKFLOW_READY)
    )

    result = await workdir.clone_workflow_impl(deps)

    assert result["status"] == "ready"
    assert "error" not in result
    assert deps.halt is None
    assert "clone_workflow" in await tool_names(deps)


@respx.mock
async def test_clone_workflow_already_in_progress_halts_on_the_armed_monitor(
    deps: TurnDeps,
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
                started_at="2026-01-01T00:00:00",
            )
        ]
    )
    respx.post(WORKFLOW_BACKCHANNEL).mock(
        return_value=refusal(409, code=ErrorCode.WORKFLOW_NOT_READY)
    )
    respx.get(WORKFLOW_STATUS_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json={"status": "cloning"})
    )

    result = await workdir.clone_workflow_impl(deps, url="http://other")

    assert "error" in result
    assert result.get("status") != "ready"
    assert deps.halt == "monitor mon-1 armed on task workflow clone"


@respx.mock
async def test_clone_workflow_already_in_progress_then_landed_says_retry(
    deps: TurnDeps,
) -> None:
    """The clone can land between the app's 409 and this follow-up read: the
    model should be told to retry its call, not that nothing is ready and
    not left waiting on a monitor that will never fire again."""
    respx.post(WORKFLOW_BACKCHANNEL).mock(
        return_value=refusal(409, code=ErrorCode.WORKFLOW_NOT_READY)
    )
    respx.get(WORKFLOW_STATUS_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json={"status": "ready"})
    )

    result = await workdir.clone_workflow_impl(deps, url="http://other")

    assert result == {"error": "workflow clone just landed, retry the call"}
    assert deps.halt is None


@respx.mock
async def test_clone_workflow_surfaces_refusal(deps: TurnDeps) -> None:
    respx.post(WORKFLOW_BACKCHANNEL).mock(
        return_value=refusal(409, "a clone is already running")
    )

    result = await workdir.clone_workflow_impl(deps, url="bad")

    assert result == {"error": "a clone is already running"}


@respx.mock
async def test_clone_workflow_422_returns_the_detail_as_an_error(
    deps: TurnDeps,
) -> None:
    respx.post(WORKFLOW_BACKCHANNEL).mock(
        return_value=refusal(422, "workflow must be an http(s) git URL")
    )

    result = await workdir.clone_workflow_impl(deps, url="bad")

    assert result == {"error": "workflow must be an http(s) git URL"}


@respx.mock
async def test_clone_workflow_model_posts_it_as_workflow(deps: TurnDeps) -> None:
    route = respx.post(WORKFLOW_BACKCHANNEL).mock(
        return_value=httpx.Response(
            200, json={"status": "pending", "task_id": "t1", "monitor_id": "mon-1"}
        )
    )

    result = await workdir.clone_workflow_impl(deps, model="pypsa-eur")

    assert route.called
    body = json.loads(route.calls[0].request.content)
    assert body == {"workflow": "pypsa-eur", "ref": None}
    assert result == {"status": "pending", "task_id": "t1", "monitor_id": "mon-1"}


@respx.mock
async def test_clone_workflow_url_posts_the_url(deps: TurnDeps) -> None:
    route = respx.post(WORKFLOW_BACKCHANNEL).mock(
        return_value=httpx.Response(
            200, json={"status": "pending", "task_id": "t1", "monitor_id": "mon-1"}
        )
    )

    result = await workdir.clone_workflow_impl(deps, url="http://repo", ref="main")

    assert route.called
    body = json.loads(route.calls[0].request.content)
    assert body == {"workflow": "http://repo", "ref": "main"}
    assert result == {"status": "pending", "task_id": "t1", "monitor_id": "mon-1"}


@respx.mock
async def test_clone_workflow_model_and_url_both_set_errors_without_a_call(
    deps: TurnDeps,
) -> None:
    route = respx.post(WORKFLOW_BACKCHANNEL)

    result = await workdir.clone_workflow_impl(
        deps, model="pypsa-eur", url="http://repo"
    )

    assert result == {"error": "pass model or url, not both"}
    assert not route.called


@respx.mock
async def test_clone_workflow_neither_set_posts_null_workflow(deps: TurnDeps) -> None:
    route = respx.post(WORKFLOW_BACKCHANNEL).mock(
        return_value=httpx.Response(
            200, json={"status": "pending", "task_id": "t1", "monitor_id": "mon-1"}
        )
    )

    result = await workdir.clone_workflow_impl(deps)

    assert route.called
    body = json.loads(route.calls[0].request.content)
    assert body == {"workflow": None, "ref": None}
    assert result == {"status": "pending", "task_id": "t1", "monitor_id": "mon-1"}


@respx.mock
async def test_list_workflow_configs_returns_configs(deps: TurnDeps) -> None:
    route = respx.get(WORKFLOW_CONFIGS_BACKCHANNEL).mock(
        return_value=httpx.Response(
            200, json={"configs": ["config.yaml", "config/test/config.validator.yaml"]}
        )
    )

    result = await workdir.list_workflow_configs_impl(deps)

    assert route.called
    assert result == {"configs": ["config.yaml", "config/test/config.validator.yaml"]}


@respx.mock
async def test_list_workflow_configs_409_names_the_armed_clone_monitor(
    deps: TurnDeps,
) -> None:
    """A 409 whose clone monitor is armed names it and halts, path-free."""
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
    respx.get(WORKFLOW_CONFIGS_BACKCHANNEL).mock(
        return_value=refusal(409, code=ErrorCode.WORKFLOW_NOT_READY)
    )
    respx.get(WORKFLOW_STATUS_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json={"status": "cloning"})
    )

    result = await workdir.list_workflow_configs_impl(deps)

    assert result == {
        "error": (
            "workflow not ready: monitor mon-1 on the clone task is armed, "
            "the session resumes when it lands"
        )
    }
    assert str(_project_path(deps)) not in result["error"]
    assert deps.halt == "monitor mon-1 armed on task workflow clone"


@respx.mock
async def test_list_workflow_configs_reports_the_failed_clones_error(
    deps: TurnDeps,
) -> None:
    respx.get(WORKFLOW_CONFIGS_BACKCHANNEL).mock(
        return_value=refusal(409, code=ErrorCode.WORKFLOW_NOT_READY)
    )
    respx.get(WORKFLOW_STATUS_BACKCHANNEL).mock(
        return_value=httpx.Response(
            200, json={"status": "failed", "error": "git clone timed out"}
        )
    )

    result = await workdir.list_workflow_configs_impl(deps)

    assert result == {
        "error": (
            "workflow clone failed: git clone timed out. Call clone_workflow to retry."
        )
    }
    assert deps.halt is None


@respx.mock
async def test_list_workflow_configs_suggests_clone_workflow_when_absent(
    deps: TurnDeps,
) -> None:
    """`absent` with no monitor armed has nothing to wait on yet."""
    respx.get(WORKFLOW_CONFIGS_BACKCHANNEL).mock(
        return_value=refusal(409, code=ErrorCode.WORKFLOW_NOT_READY)
    )
    respx.get(WORKFLOW_STATUS_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json={"status": "absent"})
    )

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


@respx.mock
async def test_query_network_posts_sql_and_returns_rows(deps: TurnDeps) -> None:
    path = "results/base.record"
    route = respx.post(QUERY_BACKCHANNEL).mock(
        return_value=httpx.Response(
            200,
            json={
                "columns": ["carrier", "p_nom"],
                "rows": [["wind", 10.0]],
                "row_count": 1,
                "truncated": False,
                "views": ["static_generators"],
            },
        )
    )

    result = await project_tools.query_network(
        run_context(deps), path, "SELECT carrier, p_nom FROM static_generators"
    )

    assert route.called
    assert json.loads(route.calls[0].request.content) == {
        "path": path,
        "sql": "SELECT carrier, p_nom FROM static_generators",
    }
    assert result["rows"] == [["wind", 10.0]]


async def test_attach_figure_missing_file_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry):
        await attach_figure_impl(deps, "missing.png", "Chart")


@pytest.mark.parametrize("bad_path", ["../escape.png", "/etc/passwd"])
async def test_attach_figure_rejects_escapes(deps: TurnDeps, bad_path: str) -> None:
    with pytest.raises(ModelRetry):
        await attach_figure_impl(deps, bad_path, "Chart")


@respx.mock
async def test_query_network_422_is_retryable_naming_the_detail(
    deps: TurnDeps,
) -> None:
    path = "results/base.record"
    respx.post(QUERY_BACKCHANNEL).mock(
        return_value=refusal(422, "only SELECT/WITH/DESCRIBE/SHOW statements allowed")
    )

    with pytest.raises(ModelRetry, match="only SELECT"):
        await project_tools.query_network(
            run_context(deps), path, "DELETE FROM static_generators"
        )


@respx.mock
async def test_query_network_404_is_retryable_naming_the_detail(
    deps: TurnDeps,
) -> None:
    """A network outside the project or whose record has gone from disk is
    retryable, not a turn-ending exception."""
    path = "results/base.record"
    respx.post(QUERY_BACKCHANNEL).mock(return_value=refusal(404, "Network not found"))

    with pytest.raises(ModelRetry, match="Network not found"):
        await project_tools.query_network(
            run_context(deps), path, "SELECT 1 FROM static_generators"
        )


@respx.mock
async def test_query_network_transport_error_is_retryable(deps: TurnDeps) -> None:
    path = "results/base.record"
    respx.post(QUERY_BACKCHANNEL).mock(side_effect=httpx.ConnectError("boom"))

    with pytest.raises(ModelRetry, match="Could not query the network"):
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


async def test_edit_file_replaces_unique_match(deps: TurnDeps) -> None:
    path = _project_path(deps)
    await workdir.write_file_impl(deps, "note.txt", "alpha beta gamma")

    result = await workdir.edit_file_impl(deps, "note.txt", "beta", "delta")

    assert result == {"path": "note.txt", "replacements": 1}
    assert (path / "note.txt").read_text() == "alpha delta gamma"


async def test_edit_file_zero_matches_is_retryable(deps: TurnDeps) -> None:
    await workdir.write_file_impl(deps, "note.txt", "alpha beta")

    with pytest.raises(ModelRetry, match="not found"):
        await workdir.edit_file_impl(deps, "note.txt", "missing", "x")


async def test_edit_file_multiple_matches_is_retryable(deps: TurnDeps) -> None:
    await workdir.write_file_impl(deps, "note.txt", "beta beta")

    with pytest.raises(ModelRetry, match="not unique"):
        await workdir.edit_file_impl(deps, "note.txt", "beta", "x")


@pytest.mark.parametrize("bad_path", ["../escape.txt", "/etc/passwd"])
async def test_edit_file_rejects_escapes(deps: TurnDeps, bad_path: str) -> None:
    with pytest.raises(ModelRetry):
        await workdir.edit_file_impl(deps, bad_path, "a", "b")


async def test_edit_file_unreadable_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry, match="Could not read"):
        await workdir.edit_file_impl(deps, "absent.txt", "a", "b")


async def test_read_file_scope_allows_path_inside_prefix(deps: TurnDeps) -> None:
    await workdir.write_file_impl(deps, "results/output.txt", "ok")

    content = await workdir.read_file_impl(
        deps, "results/output.txt", scope=("results",)
    )

    assert content == "ok"


async def test_read_file_scope_refuses_path_outside_prefix(deps: TurnDeps) -> None:
    await workdir.write_file_impl(deps, "config/base.yaml", "co2: 0.1")

    with pytest.raises(
        ModelRetry,
        match=re.escape(
            "Path 'config/base.yaml' is outside this subagent's read scope "
            "(granted: results/)."
        ),
    ):
        await workdir.read_file_impl(deps, "config/base.yaml", scope=("results",))


async def test_write_file_scope_allows_path_inside_prefix(deps: TurnDeps) -> None:
    path = _project_path(deps)

    result = await workdir.write_file_impl(
        deps, "results/out.txt", "hi", scope=("results",)
    )

    assert result == {"path": "results/out.txt", "bytes_written": 2}
    assert (path / "results/out.txt").read_text() == "hi"


async def test_write_file_scope_refuses_path_outside_prefix(deps: TurnDeps) -> None:
    with pytest.raises(
        ModelRetry,
        match=re.escape(
            "Path 'config/base.yaml' is outside this subagent's write scope "
            "(granted: results/)."
        ),
    ):
        await workdir.write_file_impl(deps, "config/base.yaml", "x", scope=("results",))


async def test_edit_file_scope_allows_path_inside_prefix(deps: TurnDeps) -> None:
    await workdir.write_file_impl(deps, "results/note.txt", "alpha beta")

    result = await workdir.edit_file_impl(
        deps, "results/note.txt", "beta", "delta", scope=("results",)
    )

    assert result == {"path": "results/note.txt", "replacements": 1}


async def test_edit_file_scope_refuses_path_outside_prefix(deps: TurnDeps) -> None:
    await workdir.write_file_impl(deps, "config/base.yaml", "alpha beta")

    with pytest.raises(
        ModelRetry,
        match=re.escape(
            "Path 'config/base.yaml' is outside this subagent's write scope "
            "(granted: results/)."
        ),
    ):
        await workdir.edit_file_impl(
            deps, "config/base.yaml", "beta", "delta", scope=("results",)
        )


async def test_file_tools_scope_prefix_equal_to_path_is_inside(
    deps: TurnDeps,
) -> None:
    """A path equal to the granted prefix itself (a file, not a dir) is inside."""
    await workdir.write_file_impl(deps, "notes", "content")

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
    await workdir.write_file_impl(deps, "results/output.txt", "ok")

    content = await workdir.read_file_impl(
        deps, "results/output.txt", scope=("results/",)
    )

    assert content == "ok"


async def test_read_file_scope_refuses_sibling_near_miss(deps: TurnDeps) -> None:
    """A path sharing the prefix as a string but not as a path segment
    (`results-old/` against a `results` grant) stays refused."""
    await workdir.write_file_impl(deps, "results-old/output.txt", "ok")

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

    result = await workdir.run_shell_impl(deps, command)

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

    result = await workdir.run_shell_impl(deps, command)

    assert "error" not in result
    assert len(rec.calls) == 1
    assert rec.calls[0]["argv"] == ["/bin/sh", "-c", command]


EXEC_TOOLS = {
    "read_file",
    "attach_figure",
    "diagnose_run",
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
    assert "git status" in instructions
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
        workdir.run_shell_impl(deps, "ls"),
        workdir.read_file_impl(deps, "a.txt"),
        workdir.write_file_impl(deps, "a.txt", "x"),
    ):
        with pytest.raises(ModelRetry, match="no project"):
            await call


async def test_workflow_status_shows_with_a_project_only(deps: TurnDeps) -> None:
    """Like clone_workflow, it only reads app state, so exec off is no bar."""
    deps.exec_config = None
    assert "workflow_status" in await tool_names(deps)

    deps.project = None
    assert "workflow_status" not in await tool_names(deps)


@respx.mock
async def test_workflow_status_relays_a_failed_clone(deps: TurnDeps) -> None:
    respx.get(WORKFLOW_STATUS_BACKCHANNEL).mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "failed",
                "workflow_url": None,
                "error": "fatal: could not read Username for 'https://github.com'",
            },
        )
    )

    result = await workdir.workflow_status_impl(deps)

    assert result == {
        "status": "failed",
        "error": "fatal: could not read Username for 'https://github.com'",
    }


@respx.mock
async def test_workflow_status_reports_ready_without_an_error_key(
    deps: TurnDeps,
) -> None:
    respx.get(WORKFLOW_STATUS_BACKCHANNEL).mock(
        return_value=httpx.Response(
            200, json={"status": "ready", "workflow_url": "http://repo", "error": None}
        )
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


class WriteRecordingExecutor:
    """Records write_text calls and writes nothing anywhere."""

    def __init__(self) -> None:
        self.writes: list[tuple[str, str, Path]] = []

    async def write_text(self, path: str, content: str, cwd: Path) -> None:
        self.writes.append((path, content, cwd))


class RefusingWriteExecutor:
    """Refuses every write, the shape a read-only VM mount produces."""

    async def write_text(self, path: str, content: str, cwd: Path) -> None:
        msg = f"The write to {path!r} was refused inside the VM"
        raise WriteRefusedError(msg)


async def test_write_file_hands_the_write_to_the_executor(deps: TurnDeps) -> None:
    """The tool never opens the host path itself. What lands on disk is the
    executor backing's business (under the microVM, the mount table's)."""
    recorder = WriteRecordingExecutor()
    deps.executor = recorder

    result = await workdir.write_file_impl(deps, "sub/note.txt", "héllo")

    root = _project_path(deps)
    assert recorder.writes == [("sub/note.txt", "héllo", root)]
    assert not (root / "sub").exists()
    assert result == {"path": "sub/note.txt", "bytes_written": len("héllo".encode())}


async def test_edit_file_reads_in_process_and_writes_through_the_executor(
    deps: TurnDeps,
) -> None:
    root = _project_path(deps)
    (root / "note.txt").write_text("alpha beta gamma")
    recorder = WriteRecordingExecutor()
    deps.executor = recorder

    result = await workdir.edit_file_impl(deps, "note.txt", "beta", "delta")

    assert result == {"path": "note.txt", "replacements": 1}
    assert recorder.writes == [("note.txt", "alpha delta gamma", root)]
    assert (root / "note.txt").read_text() == "alpha beta gamma"


async def test_write_refused_by_the_vm_surfaces_as_model_retry(
    deps: TurnDeps,
) -> None:
    deps.executor = RefusingWriteExecutor()

    with pytest.raises(ModelRetry, match=r"'results/a\.txt'"):
        await workdir.write_file_impl(deps, "results/a.txt", "x")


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


@respx.mock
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


@respx.mock
async def test_cancel_run_returns_the_body_and_never_halts(deps: TurnDeps) -> None:
    run_id = "11111111-2222-3333-4444-555555555555"
    route = respx.post(f"{RUNS_BACKCHANNEL}/{run_id}/cancel").mock(
        return_value=httpx.Response(
            200, json={"run_id": run_id, "status": "CANCELLED", "cancelled": True}
        )
    )

    result = await exec_tools.cancel_run_impl(deps, run_id)

    assert route.called
    assert result["cancelled"] is True
    assert deps.halt is None


@respx.mock
async def test_cancel_run_refusal_comes_back_as_an_error(deps: TurnDeps) -> None:
    run_id = "11111111-2222-3333-4444-555555555555"
    respx.post(f"{RUNS_BACKCHANNEL}/{run_id}/cancel").mock(
        return_value=httpx.Response(403, json={"detail": "not yours"})
    )

    result = await exec_tools.cancel_run_impl(deps, run_id)

    assert result == {"error": "not yours"}
    assert deps.halt is None


def _live(*, cancellable: bool) -> httpx.Response:
    body = {
        "run_id": LIVE_ID,
        "status": "RUNNING",
        "name": "base",
        "cancellable": cancellable,
    }
    return httpx.Response(200, json=body)


@pytest.mark.parametrize("tool", ["write_file", "edit_file"])
async def test_file_writes_refuse_while_a_run_is_live(
    deps: TurnDeps, live_route, tool: str
) -> None:
    live_route.get(LIVE_RUN_BACKCHANNEL).mock(return_value=_live(cancellable=True))
    (_project_path(deps) / "a.txt").write_text("old")
    executor = RecordingWriteExecutor()
    deps.executor = executor

    if tool == "write_file":
        result = await exec_tools.write_file_impl(deps, "a.txt", "new")
    else:
        result = await exec_tools.edit_file_impl(deps, "a.txt", "old", "new")

    assert LIVE_ID in result["error"]
    assert "RUNNING" in result["error"]
    assert f"cancel_run({LIVE_ID})" in result["error"]
    assert executor.writes == []
    assert (_project_path(deps) / "a.txt").read_text() == "old"


async def test_live_run_refusal_differs_when_not_cancellable(
    deps: TurnDeps, live_route
) -> None:
    live_route.get(LIVE_RUN_BACKCHANNEL).mock(return_value=_live(cancellable=False))

    result = await exec_tools.write_file_impl(deps, "a.txt", "new")

    assert LIVE_ID in result["error"]
    assert "cancel_run" not in result["error"]
    assert "cannot cancel it" in result["error"]


async def test_idle_writes_go_through(deps: TurnDeps) -> None:
    result = await exec_tools.write_file_impl(deps, "a.txt", "new")

    assert result["bytes_written"] == 3
    assert (_project_path(deps) / "a.txt").read_text() == "new"


@pytest.mark.parametrize("tool", ["write_file", "edit_file"])
async def test_a_live_run_5xx_fails_the_write(
    deps: TurnDeps, live_route, tool: str
) -> None:
    live_route.get(LIVE_RUN_BACKCHANNEL).mock(
        return_value=httpx.Response(500, json={"detail": "boom"})
    )
    (_project_path(deps) / "a.txt").write_text("old")

    call = (
        exec_tools.write_file_impl(deps, "a.txt", "new")
        if tool == "write_file"
        else exec_tools.edit_file_impl(deps, "a.txt", "old", "new")
    )
    result = await call
    assert "error" in result
    assert (_project_path(deps) / "a.txt").read_text() == "old"


class RecordingWriteExecutor:
    """Records write_text calls without touching disk."""

    def __init__(self) -> None:
        self.writes: list[tuple[str, str]] = []

    async def write_text(self, rel: str, content: str, root: Path) -> None:
        self.writes.append((rel, content))


@respx.mock
async def test_clone_workflow_forwards_an_arbitrary_model_id(deps: TurnDeps) -> None:
    route = respx.post(WORKFLOW_BACKCHANNEL).mock(
        return_value=httpx.Response(
            200, json={"status": "pending", "task_id": "t1", "monitor_id": "mon-1"}
        )
    )

    await tools.clone_workflow_impl(deps, model="pypsa-brand-new")

    body = json.loads(route.calls[0].request.content)
    assert body == {"workflow": "pypsa-brand-new", "ref": None}
