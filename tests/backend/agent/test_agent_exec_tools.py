"""Exec tools run and edit inside the session's project directory."""

import re
from dataclasses import replace
from pathlib import Path

import pytest
from pydantic_ai import ModelRetry
from sqlalchemy import select

from pypsa_app.backend.agent import calls, exec_tools
from pypsa_app.backend.agent.calls import workflow_not_ready
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.tree import TREE
from pypsa_app.backend.errors import UnavailableError
from pypsa_app.backend.models import (
    LedgerEntry,
    Meter,
    Project,
    ProjectRole,
    RunStatus,
)
from pypsa_app.backend.schemas.turn import (
    ArmedMonitor,
    MonitorContext,
    ProjectDirInfo,
)
from pypsa_app.backend.services.agent import turn_actions
from pypsa_app.backend.services.execution.local import build_local_exec
from pypsa_app.backend.services.metering.llm import UsageContext, usage_context
from pypsa_app.backend.services.projects import files
from pypsa_app.backend.workdir import tree
from runner.calls.call import ExecResult
from runner.errors import EnvInstallError
from tests.support.agent import (
    EXEC_TOOLS,
    deps_for,
    local_exec,
    run_context,
    tool_names,
)
from tests.support.agent_services import (
    STARTED,
    stub_live_run,
    stub_service,
    stub_workflow,
)
from tests.support.fakes.compute import FakeComputeBackend, install_fake_backend
from tests.support.fakes.envs import MANIFEST, FakeEnvs
from tests.support.fakes.executor import BusyExecutor, RecordingExecutor
from tests.support.pixi import write_fake_pixi
from tests.support.settings import settings_override
from tests.support.study import add_backend
from tests.support.users import add_member, add_user
from tests.support.workdir import add_live_run

PROJECT_ID = "11111111-1111-1111-1111-111111111111"


def _project_path(deps: TurnDeps) -> Path:
    return Path(deps.project.workdir)


def _missing_project_deps(db, tmp_path: Path) -> TurnDeps:
    missing = ProjectDirInfo(
        project_id=PROJECT_ID,
        workflow_url="http://repo",
        workdir=str(tmp_path / "projects" / "missing"),
    )
    return deps_for(
        db,
        exec=local_exec(),
        project=missing,
    )


PIXI_PREFIX = ["pixi", "run", "--manifest-path", MANIFEST, "--no-install"]


async def test_exec_tools_refuse_before_the_workflow_exists(
    engine_db, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project with no workdir and no armed clone monitor points at clone_workflow."""
    stub_workflow(monkeypatch, status="absent")
    deps = _missing_project_deps(engine_db, tmp_path)

    with pytest.raises(
        ModelRetry, match="workflow not ready, call clone_workflow first"
    ):
        await exec_tools.run_shell(run_context(deps), "ls")
    assert deps.halt is None


async def test_exec_tools_refuse_when_the_clone_failed(
    engine_db, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_workflow(monkeypatch, status="failed", error="git clone timed out")
    deps = _missing_project_deps(engine_db, tmp_path)

    with pytest.raises(
        ModelRetry,
        match=re.escape(
            "workflow clone failed: git clone timed out. Call clone_workflow to retry."
        ),
    ):
        await exec_tools.run_shell(run_context(deps), "ls")
    assert deps.halt is None


async def test_exec_tools_refuse_and_halt_when_the_clone_is_armed(
    engine_db, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`cloning` with an armed clone-task monitor names it and halts the turn."""
    stub_workflow(monkeypatch, status="cloning")
    deps = _missing_project_deps(engine_db, tmp_path)
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id="mon-1",
                kind="clone",
                subject_id="task-1",
                name="workflow clone",
                started_at=STARTED,
            )
        ]
    )

    with pytest.raises(
        ModelRetry,
        match=(
            "workflow not ready: monitor mon-1 on the workflow clone is armed, "
            "the session resumes when it lands"
        ),
    ):
        await exec_tools.run_shell(run_context(deps), "ls")
    assert deps.halt == "monitor mon-1 armed on the workflow clone"


async def test_exec_tools_refuse_without_halting_on_an_unrelated_task_monitor(
    engine_db, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An armed task monitor that is not the clone's is not mistaken for it."""
    stub_workflow(monkeypatch, status="cloning")
    deps = _missing_project_deps(engine_db, tmp_path)
    deps.monitors = MonitorContext(
        armed=[
            ArmedMonitor(
                id="mon-2",
                kind="clone",
                subject_id="task-2",
                name="some other task",
                started_at=STARTED,
            )
        ]
    )

    with pytest.raises(ModelRetry, match="workflow clone in progress, wait for it"):
        await exec_tools.run_shell(run_context(deps), "ls")
    assert deps.halt is None


async def test_workflow_not_ready_surfaces_a_failed_status_read_as_error_dict(
    engine_db, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed workflow status read comes back refusal-shaped instead of raising."""
    stub_service(
        monkeypatch,
        calls,
        "workflow_status",
        raises=UnavailableError("internal error"),
    )
    deps = _missing_project_deps(engine_db, tmp_path)

    result = await workflow_not_ready(deps)

    assert result == {
        "error": (
            "Could not read the workflow status: workflow_status failed: internal error"
        )
    }
    assert deps.halt is None


async def test_run_python_executes_in_the_project(deps: TurnDeps) -> None:
    path = _project_path(deps)

    result = await exec_tools.run_python(
        run_context(deps), "open('out.txt', 'w').write('hi')\nprint('done')"
    )

    assert result["exit_code"] == 0
    assert result["stdout"].strip() == "done"
    assert result["timed_out"] is False
    assert (path / "out.txt").read_text() == "hi"
    assert list(path.glob("*.py")) == []


async def test_run_python_passes_the_script_as_stdin_and_leaves_no_stage_file(
    deps: TurnDeps,
) -> None:
    """The script goes to the executor as stdin to `python -`, not into the tree."""
    rec = RecordingExecutor()
    deps.exec = replace(deps.exec, executor=rec)

    await exec_tools.run_python(run_context(deps), "print(1)")

    [call] = rec.calls
    assert call.stdin == "print(1)"
    assert call.argv == [deps.exec.config.python, "-"]
    assert [p for p in _project_path(deps).rglob("*") if ".git" not in p.parts] == []
    assert list(_project_path(deps).rglob(".stage-*")) == []


async def test_run_python_runs_as_the_tool_job_class(deps: TurnDeps) -> None:
    rec = RecordingExecutor()
    deps.exec = replace(deps.exec, executor=rec)

    await exec_tools.run_python(run_context(deps), "print(1)")

    assert rec.calls[0].job == "tool"
    assert rec.calls[0].timeout == deps.exec.config.timeout


async def test_run_python_output_cap_truncates(deps: TurnDeps) -> None:
    deps.exec.config.output_cap = 64

    result = await exec_tools.run_python(run_context(deps), "print('x' * 5000)")

    assert result["truncated"] is True
    assert len(result["stdout"]) <= 64


async def test_run_shell_runs_in_the_project(deps: TurnDeps) -> None:
    (_project_path(deps) / "config.yaml").write_text("co2: 0.1\n")

    result = await exec_tools.run_shell(run_context(deps), "ls")

    assert result["exit_code"] == 0
    assert "config.yaml" in result["stdout"]


async def test_file_round_trip_and_parent_dirs(deps: TurnDeps) -> None:
    path = _project_path(deps)

    written = await exec_tools.write_file(
        run_context(deps), "sub/dir/note.txt", "hello"
    )

    assert written["bytes_written"] == 5
    assert (path / "sub/dir/note.txt").read_text() == "hello"
    assert await exec_tools.read_file(run_context(deps), "sub/dir/note.txt") == "hello"


async def test_read_file_caps_content(deps: TurnDeps) -> None:
    deps.exec.config.output_cap = 10
    await exec_tools.write_file(run_context(deps), "big.txt", "y" * 100)

    content = await exec_tools.read_file(run_context(deps), "big.txt")

    assert content.startswith("y" * 10)
    assert content.endswith("...[truncated]")


@pytest.mark.parametrize("bad_path", ["../escape.txt", "/etc/passwd"])
async def test_file_tools_reject_escapes(deps: TurnDeps, bad_path: str) -> None:
    with pytest.raises(ModelRetry):
        await exec_tools.read_file(run_context(deps), bad_path)
    with pytest.raises(ModelRetry):
        await exec_tools.write_file(run_context(deps), bad_path, "x")


async def test_file_tools_reject_symlink_escape(deps: TurnDeps, tmp_path: Path) -> None:
    path = _project_path(deps)
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (path / "link.txt").symlink_to(outside)

    with pytest.raises(ModelRetry):
        await exec_tools.read_file(run_context(deps), "link.txt")
    with pytest.raises(ModelRetry):
        await exec_tools.write_file(run_context(deps), "link.txt", "overwritten")
    assert outside.read_text() == "secret"


@pytest.mark.parametrize(
    "dot_path",
    [".git/hooks/x", ".pypsa-app/x", "config/.hidden", "../x"],
)
async def test_write_tools_refuse_hidden_and_escaping_paths(
    deps: TurnDeps, dot_path: str
) -> None:
    with pytest.raises(ModelRetry):
        await exec_tools.write_file(run_context(deps), dot_path, "planted")
    with pytest.raises(ModelRetry):
        await exec_tools.edit_file(run_context(deps), dot_path, "original", "planted")
    assert not (_project_path(deps) / ".git" / "hooks" / "x").exists()
    assert not (_project_path(deps) / ".pypsa-app" / "x").exists()


async def test_write_tools_return_the_workflow_not_ready_guidance(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def not_ready(_deps: TurnDeps) -> dict[str, str]:
        return {"error": "clone in progress, wait"}

    monkeypatch.setattr(calls, "workflow_not_ready", not_ready)
    monkeypatch.setattr(tree, "has_workflow", lambda _project: False)

    with pytest.raises(ModelRetry, match="clone in progress, wait"):
        await exec_tools.write_file(run_context(deps), "a.txt", "x")


async def test_read_file_on_a_directory_is_a_retry_not_an_error_log(
    deps: TurnDeps, caplog: pytest.LogCaptureFixture
) -> None:
    (_project_path(deps) / "results").mkdir()

    with pytest.raises(ModelRetry, match="not a regular file"):
        await exec_tools.read_file(run_context(deps), "results")

    assert not [r for r in caplog.records if r.levelname == "ERROR"]


async def test_edit_file_on_a_non_utf8_file_is_retryable(deps: TurnDeps) -> None:
    (_project_path(deps) / "data.csv").write_bytes(b"\xff\xfe,1\n")

    with pytest.raises(ModelRetry, match="not UTF-8 text"):
        await exec_tools.edit_file(run_context(deps), "data.csv", "a", "b")


async def test_write_tools_refuse_a_symlink_into_git(deps: TurnDeps) -> None:
    path = _project_path(deps)
    git_config = path / ".git" / "config"
    git_config.write_text("[core]\n")
    (path / "settings.yaml").symlink_to(git_config)
    (path / "cfg").symlink_to(path / ".git")

    for link_path in ("settings.yaml", "cfg/config"):
        with pytest.raises(ModelRetry):
            await exec_tools.write_file(run_context(deps), link_path, "planted")
        with pytest.raises(ModelRetry):
            await exec_tools.edit_file(
                run_context(deps), link_path, "[core]", "planted"
            )
    assert git_config.read_text() == "[core]\n"


async def test_write_tools_replace_a_visible_symlink_not_its_target(
    deps: TurnDeps,
) -> None:
    path = _project_path(deps)
    (path / "real.yaml").write_text("original")
    (path / "alias.yaml").symlink_to(path / "real.yaml")

    await exec_tools.write_file(run_context(deps), "alias.yaml", "new value")

    assert not (path / "alias.yaml").is_symlink()
    assert (path / "alias.yaml").read_text() == "new value"
    assert (path / "real.yaml").read_text() == "original"


async def test_write_file_nests_and_read_file_refuses_dot_paths(
    deps: TurnDeps,
) -> None:
    path = _project_path(deps)
    (path / ".snakemake" / "log").mkdir(parents=True)
    (path / ".snakemake" / "log" / "run.log").write_text("hello")

    await exec_tools.write_file(run_context(deps), "config/sub/file.yaml", "a: 1")

    assert (path / "config/sub/file.yaml").read_text() == "a: 1"
    with pytest.raises(ModelRetry):
        await exec_tools.read_file(run_context(deps), ".snakemake/log/run.log")


@pytest.mark.parametrize(
    "hidden", [".pypsa-app/project.json", ".PYPSA-APP/project.json"]
)
async def test_read_file_refuses_the_app_control_dir(
    deps: TurnDeps, hidden: str
) -> None:
    path = _project_path(deps)
    (path / ".pypsa-app").mkdir()
    (path / ".pypsa-app" / "project.json").write_text('{"id": "p"}')

    with pytest.raises(ModelRetry):
        await exec_tools.read_file(run_context(deps), hidden)


async def test_a_viewer_cannot_write(
    engine_db, deps: TurnDeps, project_row: Project
) -> None:
    viewer = add_user(engine_db)
    add_member(engine_db, project_row, viewer, ProjectRole.VIEWER)
    deps.user_id = viewer.id

    with pytest.raises(ModelRetry):
        await exec_tools.write_file(run_context(deps), "a.txt", "x")
    assert not (_project_path(deps) / "a.txt").exists()


async def test_run_shell_idle_passes_a_writable_workdir(deps: TurnDeps) -> None:
    recorder = RecordingExecutor()
    deps.exec = replace(deps.exec, executor=recorder)

    await exec_tools.run_shell(run_context(deps), "ls")

    assert recorder.calls[0].policy.workdir_readonly is False


async def test_run_shell_while_live_passes_a_read_only_workdir(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_live_run(monkeypatch, cancellable=True)
    recorder = RecordingExecutor()
    deps.exec = replace(deps.exec, executor=recorder)

    await exec_tools.run_shell(run_context(deps), "ls")

    assert recorder.calls[0].policy.workdir_readonly is True


async def test_run_shell_under_local_executor_while_live_reports_the_refusal(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_live_run(monkeypatch, cancellable=True)

    result = await exec_tools.run_shell(run_context(deps), "ls")

    assert "A run is live on this project" in result["error"]


async def test_dry_run_while_live_passes_a_read_only_workdir(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_live_run(monkeypatch, cancellable=True)
    recorder = RecordingExecutor()
    deps.exec = replace(deps.exec, executor=recorder)

    await exec_tools.dry_run(run_context(deps))

    assert recorder.calls[0].job == "dryrun"
    assert recorder.calls[0].policy.workdir_readonly is True


async def test_run_shell_reports_a_live_run_lookup_failure_as_an_error(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    stub_service(
        monkeypatch,
        turn_actions,
        "session_live_run",
        raises=UnavailableError("boom"),
    )
    recorder = RecordingExecutor()
    deps.exec = replace(deps.exec, executor=recorder)

    result = await exec_tools.run_shell(run_context(deps), "ls")

    assert "error" in result
    assert recorder.calls == []


async def test_run_python_reports_executor_error_as_error_dict(
    deps: TurnDeps,
) -> None:
    deps.exec = replace(deps.exec, executor=BusyExecutor())

    result = await exec_tools.run_python(run_context(deps), "print(1)")

    assert result == {"error": "no VM slot available, try again shortly"}


async def test_run_shell_reports_executor_error_as_error_dict(deps: TurnDeps) -> None:
    deps.exec = replace(deps.exec, executor=BusyExecutor())

    result = await exec_tools.run_shell(run_context(deps), "ls")

    assert result == {"error": "no VM slot available, try again shortly"}


async def test_dry_run_reports_executor_error_as_error_dict(
    deps: TurnDeps,
) -> None:
    deps.exec = replace(deps.exec, executor=BusyExecutor())

    result = await exec_tools.dry_run(run_context(deps), configfile="config.yaml")

    assert result == {"error": "no VM slot available, try again shortly"}


async def test_dry_run_reports_an_env_install_failure_and_runs_nothing(
    deps: TurnDeps,
) -> None:
    rec = RecordingExecutor()
    deps.exec = replace(deps.exec, executor=rec)
    deps.exec = replace(
        deps.exec, envs=FakeEnvs(EnvInstallError("pixi install failed: no space"))
    )

    result = await exec_tools.dry_run(run_context(deps), configfile="config.yaml")

    assert result == {"error": "pixi install failed: no space"}
    assert rec.calls == []


async def test_dry_run_builds_argv_with_n_first(deps: TurnDeps) -> None:
    rec = RecordingExecutor()
    deps.exec = replace(deps.exec, executor=rec)

    result = await exec_tools.dry_run(
        run_context(deps), targets=["all"], configfile="config.yaml", extra_args=["-p"]
    )

    argv = rec.calls[0].argv
    assert argv == [
        *PIXI_PREFIX,
        "snakemake",
        "-n",
        "--configfile",
        "config.yaml",
        "-p",
        "--",
        "all",
    ]
    assert result["exit_code"] == 0


async def test_dry_run_keeps_n_even_with_conflicting_args(
    deps: TurnDeps,
) -> None:
    rec = RecordingExecutor()
    deps.exec = replace(deps.exec, executor=rec)

    await exec_tools.dry_run(
        run_context(deps), extra_args=["--forceall", "--cores", "8"]
    )

    argv = rec.calls[0].argv
    assert argv[:7] == [*PIXI_PREFIX, "snakemake", "-n"]
    assert argv == [*PIXI_PREFIX, "snakemake", "-n", "--forceall", "--cores", "8"]


async def test_dry_run_spawns_the_executors_pixi(deps: TurnDeps) -> None:
    rec = RecordingExecutor()
    rec.pixi = "/opt/pixi/bin/pixi"
    deps.exec = replace(deps.exec, executor=rec)

    await exec_tools.dry_run(run_context(deps))

    assert rec.calls[0].argv[:2] == ["/opt/pixi/bin/pixi", "run"]


async def test_dry_run_names_a_pixi_it_cannot_start(
    deps: TurnDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `env` and `sh` resolve, a bare `pixi` does not.
    monkeypatch.setenv("PATH", "/usr/bin:/bin")

    result = await exec_tools.dry_run(run_context(deps))

    assert result["exit_code"] == -1
    assert result["stderr"].startswith("could not start pixi")


async def test_local_exec_dry_runs_with_the_configured_pixi(
    deps: TurnDeps, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    (tmp_path / "bin").mkdir()
    log = tmp_path / "argv.log"
    pixi = write_fake_pixi(tmp_path / "bin", argv_log=log)
    configured = settings_override(
        mode="server",
        exec_runtime="unsafe-process",
        pixi_path=str(pixi),
        data_dir=str(tmp_path / "data"),
    )
    workdir = _project_path(deps)
    (workdir / "pixi.lock").write_text("version: 6\n")
    (workdir / "pixi.toml").write_text("[project]\nname = 'x'\n")
    surface = build_local_exec(configured).surface()
    deps.exec = replace(deps.exec, executor=surface.executor, envs=surface.envs)

    result = await exec_tools.dry_run(run_context(deps))

    assert result["exit_code"] == 0, result
    # Only a `run snakemake` call logs the manifest and the workdir it ran in.
    logged = log.read_text().splitlines()
    assert any(line.startswith("MANIFEST=") for line in logged)
    assert f"PWD={workdir}" in logged


async def test_dry_run_merges_repeated_sticky_flags(
    deps: TurnDeps,
) -> None:
    rec = RecordingExecutor()
    deps.exec = replace(deps.exec, executor=rec)

    await exec_tools.dry_run(
        run_context(deps),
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

    assert rec.calls[0].argv == [
        *PIXI_PREFIX,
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
async def test_dry_run_refuses_listed_flag_before_any_side_effect(
    deps: TurnDeps,
    extra_args: list[str],
    named: list[str],
) -> None:
    rec = RecordingExecutor()
    deps.exec = replace(deps.exec, executor=rec)
    result = await exec_tools.dry_run(run_context(deps), extra_args=extra_args)

    for fragment in named:
        assert fragment in result["error"]
    assert rec.calls == []


async def test_dry_run_uses_dryrun_timeout_and_job_class(
    deps: TurnDeps,
) -> None:
    rec = RecordingExecutor()
    deps.exec = replace(deps.exec, executor=rec)
    deps.exec.config.timeout = 42
    deps.exec.config.dryrun_timeout = 99

    await exec_tools.dry_run(run_context(deps))

    assert rec.calls[0].timeout == 99
    assert rec.calls[0].job == "dryrun"
    assert rec.calls[0].cwd == _project_path(deps)


async def test_edit_file_replaces_unique_match(deps: TurnDeps) -> None:
    path = _project_path(deps)
    await exec_tools.write_file(run_context(deps), "note.txt", "alpha beta gamma")

    result = await exec_tools.edit_file(run_context(deps), "note.txt", "beta", "delta")

    assert result == {"path": "note.txt", "replacements": 1}
    assert (path / "note.txt").read_text() == "alpha delta gamma"


async def test_edit_file_zero_matches_is_retryable(deps: TurnDeps) -> None:
    await exec_tools.write_file(run_context(deps), "note.txt", "alpha beta")

    with pytest.raises(ModelRetry, match="not found"):
        await exec_tools.edit_file(run_context(deps), "note.txt", "missing", "x")


async def test_edit_file_multiple_matches_is_retryable(deps: TurnDeps) -> None:
    await exec_tools.write_file(run_context(deps), "note.txt", "beta beta")

    with pytest.raises(ModelRetry, match="not unique"):
        await exec_tools.edit_file(run_context(deps), "note.txt", "beta", "x")


@pytest.mark.parametrize("bad_path", ["../escape.txt", "/etc/passwd"])
async def test_edit_file_rejects_escapes(deps: TurnDeps, bad_path: str) -> None:
    with pytest.raises(ModelRetry):
        await exec_tools.edit_file(run_context(deps), bad_path, "a", "b")


async def test_edit_file_unreadable_is_retryable(deps: TurnDeps) -> None:
    with pytest.raises(ModelRetry):
        await exec_tools.edit_file(run_context(deps), "absent.txt", "a", "b")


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
    deps.exec = replace(deps.exec, executor=rec)

    result = await exec_tools.run_shell(run_context(deps), command)

    assert "error" in result
    assert "dry_run tool" in result["error"]
    assert "run_config" in result["error"]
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
    deps.exec = replace(deps.exec, executor=rec)

    result = await exec_tools.run_shell(run_context(deps), command)

    assert "error" not in result
    assert len(rec.calls) == 1
    assert rec.calls[0].argv == ["/bin/sh", "-c", command]


async def test_exec_tools_hidden_without_exec_config(deps: TurnDeps) -> None:
    deps.exec = None

    names = await tool_names(deps)

    assert names & EXEC_TOOLS == set()
    assert {"list_networks", "save_report"} <= names


async def test_exec_tools_exposed_with_exec_config_and_project(deps: TurnDeps) -> None:
    names = await tool_names(deps)

    assert EXEC_TOOLS <= names
    assert "clone_workflow" in names


async def test_read_file_refuses_a_symlink_planted_at_the_resolved_path(
    deps: TurnDeps, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A symlink swapped in after the path check is refused by the open itself."""
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    root = _project_path(deps)
    (root / "data.txt").symlink_to(outside)
    # the path check saw a regular file here
    monkeypatch.setattr(tree, "resolve_visible", lambda _project, p, **_: root / p)

    with pytest.raises(ModelRetry, match="Could not read"):
        await exec_tools.read_file(run_context(deps), "data.txt")


@pytest.mark.parametrize("tool", ["write_file", "edit_file"])
async def test_file_writes_refuse_while_a_run_is_live(
    engine_db, deps: TurnDeps, project_row: Project, tool: str
) -> None:
    run = add_live_run(engine_db, project_row, RunStatus.RUNNING)
    (_project_path(deps) / "a.txt").write_text("old")

    if tool == "write_file":
        result = await exec_tools.write_file(run_context(deps), "a.txt", "new")
    else:
        result = await exec_tools.edit_file(run_context(deps), "a.txt", "old", "new")

    assert str(run.id) in result["error"]
    assert f"cancel_run({run.id})" in result["error"]
    assert (_project_path(deps) / "a.txt").read_text() == "old"


async def test_idle_writes_go_through(deps: TurnDeps) -> None:
    result = await exec_tools.write_file(run_context(deps), "a.txt", "new")

    assert result["bytes_written"] == 3
    assert (_project_path(deps) / "a.txt").read_text() == "new"


@pytest.mark.parametrize(
    "pin", ["run_python", "n.statistics", "clone_workflow", "git status"]
)
def test_exec_family_text_teaches(pin: str) -> None:
    assert pin in TREE.family("exec")


def test_exec_off_text_says_analysis_needs_code_execution() -> None:
    off = TREE.family_off("exec")
    assert off is not None
    assert "analysis needs code execution" in off.lower()


async def _cluster_only(
    engine_db, project_row: Project, remote: dict[str, bytes]
) -> FakeComputeBackend:
    add_backend(engine_db, "slurm", local=False)
    fake = install_fake_backend(
        FakeComputeBackend(shares_storage=False, remote_files=remote)
    )
    await files.refresh(engine_db, project_row, "slurm")
    return fake


async def test_read_file_fetches_a_small_cluster_only_file(
    deps: TurnDeps, engine_db, project_row: Project
) -> None:
    await _cluster_only(engine_db, project_row, {"out/small.txt": b"hello"})

    assert await exec_tools.read_file(run_context(deps), "out/small.txt") == "hello"


async def test_read_file_above_the_cap_refuses_and_names_fetch_files(
    deps: TurnDeps, engine_db, project_row: Project
) -> None:
    fake = await _cluster_only(
        engine_db, project_row, {"out/big.nc": b"x" * (1024 * 1024 + 1)}
    )

    with pytest.raises(
        ModelRetry, match=r"fetch_files.*out/big\.nc|out/big\.nc.*fetch_files"
    ) as e:
        await exec_tools.read_file(run_context(deps), "out/big.nc")
    assert "slurm" in str(e.value)
    assert fake.fetched == []


async def test_fetch_files_reports_filling_with_progress_above_the_threshold(
    deps: TurnDeps, engine_db, project_row: Project
) -> None:
    await _cluster_only(
        engine_db, project_row, {"out/a.nc": b"aaaa", "out/b.nc": b"bb"}
    )
    settings_override(files_inline_fetch_mib=0)

    result = await exec_tools.fetch_files(run_context(deps), ["out"])

    assert "out: filling, 2 files, 6 bytes" in result
    assert "/6 bytes" in result


def _vm_result(seconds: float = 10.0, cpus: int = 2) -> ExecResult:
    return ExecResult(
        stdout="",
        stderr="",
        exit_code=0,
        truncated=False,
        timed_out=False,
        vm_seconds=seconds,
        vm_cpus=cpus,
    )


def _exec_rows(db) -> list[LedgerEntry]:
    db.expire_all()
    return list(db.scalars(select(LedgerEntry)))


def _context(deps: TurnDeps) -> UsageContext:
    return UsageContext(deps.user_id, deps.project_id, None)


async def test_a_tool_call_in_a_usage_context_writes_one_exec_row(
    deps: TurnDeps, engine_db
) -> None:
    settings_override(billing_exec_cpu_hour_rate=3.6)
    deps.exec = replace(deps.exec, executor=RecordingExecutor(result=_vm_result()))

    with usage_context(_context(deps)):
        await exec_tools.run_python(run_context(deps), "print(1)")

    (row,) = _exec_rows(engine_db)
    assert (row.meter, row.resource, row.unit) == (Meter.EXEC, "tool", "core_second")
    assert row.quantity == 20
    assert row.unit_price == 1000
    assert row.source_kind == "exec_call"
    assert row.user_id == deps.user_id


async def test_a_dry_run_writes_a_dryrun_row(deps: TurnDeps, engine_db) -> None:
    settings_override(billing_exec_cpu_hour_rate=3.6)
    deps.exec = replace(deps.exec, executor=RecordingExecutor(result=_vm_result()))

    with usage_context(_context(deps)):
        await exec_tools.dry_run_impl(deps)

    (row,) = _exec_rows(engine_db)
    assert (row.meter, row.resource) == (Meter.EXEC, "dryrun")


async def test_the_default_rate_writes_a_zero_priced_row(
    deps: TurnDeps, engine_db
) -> None:
    settings_override(billing_exec_cpu_hour_rate=0.0)
    deps.exec = replace(deps.exec, executor=RecordingExecutor(result=_vm_result()))

    with usage_context(_context(deps)):
        await exec_tools.run_python(run_context(deps), "print(1)")

    (row,) = _exec_rows(engine_db)
    assert row.quantity == 20
    assert row.unit_price == 0
    assert row.amount == 0


async def test_an_unsafe_process_call_writes_no_row(deps: TurnDeps, engine_db) -> None:
    settings_override(billing_exec_cpu_hour_rate=3.6)

    with usage_context(_context(deps)):
        await exec_tools.run_python(run_context(deps), "print(1)")

    assert _exec_rows(engine_db) == []


async def test_a_call_outside_a_usage_context_writes_no_row(
    deps: TurnDeps, engine_db
) -> None:
    settings_override(billing_exec_cpu_hour_rate=3.6)
    deps.exec = replace(deps.exec, executor=RecordingExecutor(result=_vm_result()))

    await exec_tools.run_python(run_context(deps), "print(1)")

    assert _exec_rows(engine_db) == []
