"""Exec tools run and edit inside the session's project directory."""

import json
from pathlib import Path

import httpx
import pytest
import respx
from pydantic_ai import ModelRetry
from pydantic_ai.models.test import TestModel

from agent import tools, workdir
from agent.executor import ExecResult, LocalExecutor, SandboxBusyError
from agent.interview import project_instructions_text
from agent.schemas import ExecConfig, ProjectDirInfo
from agent.tools import TurnDeps
from tests.helpers.agent import run_context, tool_names

PROMOTE_BACKCHANNEL = "http://app:8000/api/v1/agent/networks/promote"
RUNS_BACKCHANNEL = "http://app:8000/api/v1/agent/runs"
WORKSPACE_BACKCHANNEL = "http://app:8000/api/v1/agent/workspace"
WORKFLOW_CONFIGS_BACKCHANNEL = "http://app:8000/api/v1/agent/workflow-configs"
FIGURES_BACKCHANNEL = "http://app:8000/api/v1/agent/figures"

PROJECT_ID = "11111111-1111-1111-1111-111111111111"


@pytest.fixture
def exec_config() -> ExecConfig:
    return ExecConfig(
        python="python3",
        timeout=30,
        output_cap=4096,
        default_repo_url="http://repo",
        dryrun_timeout=300,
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


async def test_exec_tools_refuse_before_the_workspace_exists(
    exec_config: ExecConfig, tmp_path: Path
) -> None:
    """A launcher-fresh project has no workdir on disk yet, and the exec tools
    must say so instead of leaking the subprocess errno."""
    missing = ProjectDirInfo(
        project_id=PROJECT_ID,
        workflow_url="http://repo",
        workdir=str(tmp_path / "projects" / "missing"),
    )
    async with httpx.AsyncClient() as http:
        deps = TurnDeps(
            app_base_url="http://app:8000",
            turn_token="tok",
            http=http,
            exec_config=exec_config,
            project=missing,
            executor=LocalExecutor(),
        )
        with pytest.raises(ModelRetry, match="workspace does not exist yet"):
            await workdir.run_shell_impl(deps, "ls")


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


class RecordingExecutor:
    """Records every run call and returns a canned success result."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    async def run(self, argv, cwd, timeout, output_cap, *, job="tool"):  # noqa: ASYNC109 matches the Executor protocol
        self.calls.append(
            {
                "argv": argv,
                "cwd": cwd,
                "timeout": timeout,
                "output_cap": output_cap,
                "job": job,
            }
        )
        return ExecResult(
            stdout="dry run", stderr="", exit_code=0, truncated=False, timed_out=False
        )


class BusyExecutor:
    """Always raises SandboxBusyError, simulating admission exhaustion."""

    async def run(self, argv, cwd, timeout, output_cap, *, job="tool"):  # noqa: ASYNC109 matches the Executor protocol
        raise SandboxBusyError("no sandbox slot available, try again shortly")


async def test_run_python_reports_executor_error_as_error_dict(
    deps: TurnDeps,
) -> None:
    deps.executor = BusyExecutor()

    result = await workdir.run_python_impl(deps, "print(1)")

    assert result == {"error": "no sandbox slot available, try again shortly"}


async def test_run_shell_reports_executor_error_as_error_dict(deps: TurnDeps) -> None:
    deps.executor = BusyExecutor()

    result = await workdir.run_shell_impl(deps, "ls")

    assert result == {"error": "no sandbox slot available, try again shortly"}


async def test_snakemake_dry_run_reports_executor_error_as_error_dict(
    deps: TurnDeps,
) -> None:
    deps.executor = BusyExecutor()

    result = await workdir.snakemake_impl(deps, configfile="config.yaml")

    assert result == {"error": "no sandbox slot available, try again shortly"}


async def test_snakemake_dry_run_builds_argv_with_n_first(deps: TurnDeps) -> None:
    rec = RecordingExecutor()
    deps.executor = rec

    result = await workdir.snakemake_impl(
        deps, targets=["all"], configfile="config.yaml", extra_args=["-p"]
    )

    argv = rec.calls[0]["argv"]
    # --configfile last: it takes several files and would swallow the target.
    assert argv == [
        "pixi",
        "run",
        "snakemake",
        "-n",
        "-p",
        "all",
        "--configfile",
        "config.yaml",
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
            201, json={"run_id": run_id, "status": "queued", "name": "run-x"}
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
        "backend_id": None,
    }
    assert result == {"run_id": run_id, "status": "queued", "name": "run-x"}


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
async def test_promote_network_dispatches_and_returns_reference(
    deps: TurnDeps,
) -> None:
    network_id = "22222222-3333-4444-5555-666666666666"
    route = respx.post(PROMOTE_BACKCHANNEL).mock(
        return_value=httpx.Response(201, json={"network_id": network_id, "name": "net"})
    )

    result = await workdir.promote_network_impl(deps, "data/net.nc", run_id="r1")

    assert route.called
    body = json.loads(route.calls[0].request.content)
    assert body == {"path": "data/net.nc", "run_id": "r1"}
    assert result == {"network_id": network_id, "name": "net"}


@respx.mock
async def test_promote_network_surfaces_error(deps: TurnDeps) -> None:
    respx.post(PROMOTE_BACKCHANNEL).mock(
        return_value=httpx.Response(
            422, json={"detail": "Only .h5, .nc, .xlsx files are accepted"}
        )
    )

    result = await workdir.promote_network_impl(deps, "data/foo.txt")

    assert "error" in result
    assert ".nc" in result["error"]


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
            },
        )
    )

    result = await workdir.get_run_status_impl(deps, run_id)

    assert result["status"] == "running"
    assert result["jobs_finished"] == 2
    assert result["total_job_count"] == 10


@respx.mock
async def test_get_run_status_surfaces_404_as_readable_error(deps: TurnDeps) -> None:
    run_id = "11111111-2222-3333-4444-555555555555"
    respx.get(f"{RUNS_BACKCHANNEL}/{run_id}").mock(
        return_value=httpx.Response(404, json={"detail": "Run not found."})
    )

    result = await workdir.get_run_status_impl(deps, run_id)

    assert "error" in result
    assert "not found" in result["error"].lower()


@respx.mock
async def test_create_workspace_dispatches_and_returns_pending(deps: TurnDeps) -> None:
    route = respx.post(WORKSPACE_BACKCHANNEL).mock(
        return_value=httpx.Response(200, json={"status": "pending", "task_id": "t1"})
    )

    result = await workdir.create_workspace_impl(
        deps, workflow="http://repo", ref="main"
    )

    assert route.called
    body = json.loads(route.calls[0].request.content)
    assert body == {"workflow": "http://repo", "ref": "main"}
    assert result == {"status": "pending", "task_id": "t1"}


@respx.mock
async def test_create_workspace_repeat_reports_ready(deps: TurnDeps) -> None:
    respx.post(WORKSPACE_BACKCHANNEL).mock(
        return_value=httpx.Response(
            409, json={"detail": "project already has a workspace"}
        )
    )

    result = await workdir.create_workspace_impl(deps)

    assert result["status"] == "ready"
    assert "error" not in result


@respx.mock
async def test_create_workspace_pin_conflict_surfaces_error(deps: TurnDeps) -> None:
    respx.post(WORKSPACE_BACKCHANNEL).mock(
        return_value=httpx.Response(
            409, json={"detail": "project is already pinned to a different workflow"}
        )
    )

    result = await workdir.create_workspace_impl(deps, workflow="http://other")

    assert "error" in result
    assert "already pinned" in result["error"]
    assert result.get("status") != "ready"


@respx.mock
async def test_create_workspace_surfaces_error(deps: TurnDeps) -> None:
    respx.post(WORKSPACE_BACKCHANNEL).mock(
        return_value=httpx.Response(
            422, json={"detail": "workflow must be an http(s) git URL"}
        )
    )

    result = await workdir.create_workspace_impl(deps, workflow="bad")

    assert "error" in result
    assert "status" not in result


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
async def test_list_workflow_configs_surfaces_no_clone_error_path_free(
    deps: TurnDeps,
) -> None:
    detail = "workspace not ready"
    respx.get(WORKFLOW_CONFIGS_BACKCHANNEL).mock(
        return_value=httpx.Response(409, json={"detail": detail})
    )

    result = await workdir.list_workflow_configs_impl(deps)

    assert result == {"error": detail}
    assert str(_project_path(deps)) not in result["error"]


async def test_list_workflow_configs_visible_without_exec_config(
    deps: TurnDeps,
) -> None:
    """Like create_workspace, this only calls the app's back channel, so it
    stays available with a project even when exec is off."""
    deps.exec_config = None

    names = await tool_names(deps)

    assert "list_workflow_configs" in names
    assert names & EXEC_TOOLS == set()


@respx.mock
async def test_attach_figure_posts_multipart_and_returns_reference(
    deps: TurnDeps,
) -> None:
    path = _project_path(deps)
    (path / "chart.png").write_bytes(b"\x89PNGdata")
    route = respx.post(FIGURES_BACKCHANNEL).mock(
        return_value=httpx.Response(
            201,
            json={
                "figure_id": "abc123.png",
                "name": "Chart",
                "caption": "a caption",
                "media_type": "image/png",
            },
        )
    )

    result = await workdir.attach_figure_impl(deps, "chart.png", "Chart", "a caption")

    assert route.called
    body = route.calls[0].request.read()
    assert b"chart.png" in body
    assert b"\x89PNGdata" in body
    assert b'name="name"' in body
    assert b"Chart" in body
    assert b'name="caption"' in body
    assert b"a caption" in body
    assert result == {
        "figure_id": "abc123.png",
        "name": "Chart",
        "caption": "a caption",
        "media_type": "image/png",
    }


async def test_attach_figure_missing_file_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry):
        await workdir.attach_figure_impl(deps, "missing.png", "Chart")


@pytest.mark.parametrize("bad_path", ["../escape.png", "/etc/passwd"])
async def test_attach_figure_rejects_escapes(deps: TurnDeps, bad_path: str) -> None:
    with pytest.raises(ModelRetry):
        await workdir.attach_figure_impl(deps, bad_path, "Chart")


@respx.mock
async def test_attach_figure_surfaces_backend_error_as_retry(deps: TurnDeps) -> None:
    path = _project_path(deps)
    (path / "chart.txt").write_bytes(b"not an image")
    respx.post(FIGURES_BACKCHANNEL).mock(
        return_value=httpx.Response(422, json={"detail": "unsupported figure type"})
    )

    with pytest.raises(ModelRetry, match="unsupported figure type"):
        await workdir.attach_figure_impl(deps, "chart.txt", "Chart")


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
    "promote_network",
    "attach_figure",
}
# The one that shows from the first scoping turn: the checkout must be
# materialized and readable before anything else happens.
WORKSPACE_TOOLS = {"read_file"}


async def test_exec_tools_hidden_without_exec_config(deps: TurnDeps) -> None:
    deps.exec_config = None

    names = await tool_names(deps)

    assert names & EXEC_TOOLS == set()
    # create_workspace only queues an app-owned clone, so it stays available
    # with a project even when exec is off.
    assert "create_workspace" in names
    assert "list_networks" in names
    # A project session's report is report.md, never an app report document.
    assert "save_report" not in names


async def test_exec_tools_hidden_without_project(deps: TurnDeps) -> None:
    deps.project = None

    names = await tool_names(deps)

    assert names & EXEC_TOOLS == set()
    assert "create_workspace" not in names
    assert {"list_networks", "save_report"} <= names


async def test_exec_tools_exposed_with_exec_config_and_project(deps: TurnDeps) -> None:
    names = await tool_names(deps)

    assert EXEC_TOOLS <= names
    assert "create_workspace" in names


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


async def test_project_instructions_without_exec_config(deps: TurnDeps) -> None:
    """A project without an exec config still hears the workdir and clone
    guidance, since create_workspace only queues an app-owned clone."""
    deps.exec_config = None

    instructions = tools.project_instructions(run_context(deps))

    assert str(_project_path(deps)) in instructions
    assert "create_workspace" in instructions


async def test_project_instructions_empty_without_project(deps: TurnDeps) -> None:
    deps.project = None

    instructions = tools.project_instructions(run_context(deps))

    assert instructions == ""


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


async def test_workspace_status_shows_with_a_project_only(deps: TurnDeps) -> None:
    """Like create_workspace, it only reads app state, so exec off is no bar."""
    deps.exec_config = None
    assert "workspace_status" in await tool_names(deps)

    deps.project = None
    assert "workspace_status" not in await tool_names(deps)


@respx.mock
async def test_workspace_status_relays_a_failed_clone(deps: TurnDeps) -> None:
    respx.get(WORKSPACE_BACKCHANNEL).mock(
        return_value=httpx.Response(
            200,
            json={
                "status": "failed",
                "workflow_url": None,
                "error": "fatal: could not read Username for 'https://github.com'",
            },
        )
    )

    result = await workdir.workspace_status_impl(deps)

    assert result == {
        "status": "failed",
        "error": "fatal: could not read Username for 'https://github.com'",
    }


@respx.mock
async def test_workspace_status_reports_ready_without_an_error_key(
    deps: TurnDeps,
) -> None:
    respx.get(WORKSPACE_BACKCHANNEL).mock(
        return_value=httpx.Response(
            200, json={"status": "ready", "workflow_url": "http://repo", "error": None}
        )
    )

    assert await workdir.workspace_status_impl(deps) == {"status": "ready"}


def test_project_instructions_branch_on_the_workspace_state(tmp_path: Path) -> None:
    """A failed clone is relayed with its reason and never retried on the
    model's own; a pending one is checked, not re-queued; a ready one needs
    no clone talk at all; an absent one asks for the clone."""
    root = tmp_path / "wd"

    failed = project_instructions_text(
        root, None, "failed", "fatal: could not read Username"
    )
    assert "fatal: could not read Username" in failed
    assert "do not retry" in failed
    assert "call create_workspace to clone" not in failed

    pending = project_instructions_text(root, "http://repo", "pending")
    assert "workspace_status" in pending
    assert "Do not call create_workspace" in pending

    ready = project_instructions_text(root, "http://repo", "ready")
    assert "checkout of http://repo" in ready
    assert "create_workspace" not in ready
    assert "workspace_status" not in ready

    absent = project_instructions_text(root, None)
    assert "call create_workspace" in absent


async def test_instructions_carry_the_failed_clone_reason(deps: TurnDeps) -> None:
    assert deps.project is not None
    deps.project.workspace_status = "failed"
    deps.project.workspace_error = "fatal: could not read Username"

    instructions = tools.project_instructions(run_context(deps))

    assert "fatal: could not read Username" in instructions
