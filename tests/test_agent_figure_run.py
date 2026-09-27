"""run_figure_script: its own behavioral suite (script output, failures,
oversized/unlinked/symlinked output, timeouts) plus its figure-specific
messages, plus the POST /figures/run route's disabled-runtime refusal.
The generic `run_script`/`stream_script` seam it wraps is covered on its
own in tests/test_agent_script_run.py."""

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import agent.main as agent_main
from agent.executor import LocalExecutor, VmBusyError
from agent.figure_run import FIGURE_JSON_MAX_BYTES, run_figure_script
from agent.schemas import ExecConfig, ProjectDirInfo


def _exec_config(**overrides: Any) -> ExecConfig:
    values: dict[str, Any] = {
        "python": sys.executable,
        "timeout": 10,
        "output_cap": 65536,
        "default_repo_url": "http://repo",
        "dryrun_timeout": 300,
        "report_run_timeout": 600,
    }
    values.update(overrides)
    return ExecConfig(**values)


def _project(workdir: Path) -> ProjectDirInfo:
    return ProjectDirInfo(project_id="p1", workdir=str(workdir))


async def test_script_writing_a_spec_returns_ok_with_the_text(tmp_path: Path) -> None:
    script = "import json, sys\njson.dump({'kind': 'plot'}, open(sys.argv[1], 'w'))\n"

    result = await run_figure_script(
        LocalExecutor(),
        script=script,
        exec_config=_exec_config(),
        project=_project(tmp_path),
    )

    assert result.ok is True
    assert result.error is None
    assert result.exit_code == 0
    assert result.figure_json is not None
    assert json.loads(result.figure_json) == {"kind": "plot"}


async def test_failing_script_returns_ok_false_with_stderr_and_exit_code(
    tmp_path: Path,
) -> None:
    script = "import sys\nsys.stderr.write('boom')\nsys.exit(2)\n"

    result = await run_figure_script(
        LocalExecutor(),
        script=script,
        exec_config=_exec_config(),
        project=_project(tmp_path),
    )

    assert result.ok is False
    assert result.exit_code == 2
    assert "boom" in result.stderr
    assert result.error == "The script exited with 2"
    assert result.figure_json is None


async def test_script_writing_nothing_reports_the_argv_message(tmp_path: Path) -> None:
    script = "pass\n"

    result = await run_figure_script(
        LocalExecutor(),
        script=script,
        exec_config=_exec_config(),
        project=_project(tmp_path),
    )

    assert result.ok is False
    assert result.error == "The script wrote nothing to sys.argv[1]"
    assert result.figure_json is None


async def test_oversized_output_is_refused(tmp_path: Path) -> None:
    script = (
        "import sys\n"
        f"open(sys.argv[1], 'w').write('a' * ({FIGURE_JSON_MAX_BYTES} + 1))\n"
    )

    result = await run_figure_script(
        LocalExecutor(),
        script=script,
        exec_config=_exec_config(),
        project=_project(tmp_path),
    )

    assert result.ok is False
    assert result.error == "figure.json exceeds 8 MiB"
    assert result.figure_json is None


async def test_unlinked_output_is_refused_not_a_500(tmp_path: Path) -> None:
    """A script that writes sys.argv[1] and unlinks it again leaves nothing
    to read back; that must come back as the wrote-nothing refusal, not an
    unhandled FileNotFoundError."""
    script = (
        "import os, sys\n"
        "open(sys.argv[1], 'w').write('x')\n"
        "os.unlink(sys.argv[1])\n"
    )

    result = await run_figure_script(
        LocalExecutor(),
        script=script,
        exec_config=_exec_config(),
        project=_project(tmp_path),
    )

    assert result.ok is False
    assert result.figure_json is None
    assert result.error == "The script wrote nothing to sys.argv[1]"


async def test_symlinked_output_is_refused_not_read(tmp_path: Path) -> None:
    """A script that symlinks sys.argv[1] elsewhere must not have that
    target read back to the caller as figure_json."""
    workdir = tmp_path / "work"
    workdir.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("do not leak")
    script = f"import os, sys\nos.symlink({str(secret)!r}, sys.argv[1])\n"

    result = await run_figure_script(
        LocalExecutor(),
        script=script,
        exec_config=_exec_config(),
        project=_project(workdir),
    )

    assert result.ok is False
    assert result.figure_json is None
    assert result.error == (
        "The script replaced sys.argv[1] with something other than a regular file"
    )
    assert secret.read_text() == "do not leak"


async def test_temp_files_are_gone_afterwards(tmp_path: Path) -> None:
    script = "import json, sys\njson.dump({}, open(sys.argv[1], 'w'))\n"

    await run_figure_script(
        LocalExecutor(),
        script=script,
        exec_config=_exec_config(),
        project=_project(tmp_path),
    )

    assert list(tmp_path.iterdir()) == []  # noqa: ASYNC240 single cheap local-FS listing


async def test_timed_out_script_reports_the_timeout_message(tmp_path: Path) -> None:
    script = "import time\ntime.sleep(300)\n"

    result = await run_figure_script(
        LocalExecutor(),
        script=script,
        exec_config=_exec_config(timeout=1),
        project=_project(tmp_path),
    )

    assert result.ok is False
    assert result.timed_out is True
    assert result.error == "The script timed out after 1 s"
    assert result.figure_json is None


def _figure_run_body() -> dict[str, Any]:
    return {
        "user_id": "u1",
        "script": "import json, sys\njson.dump({}, open(sys.argv[1], 'w'))\n",
        "exec": {
            "python": "python3",
            "timeout": 30,
            "output_cap": 4096,
            "default_repo_url": "http://repo",
            "dryrun_timeout": 300,
            "report_run_timeout": 600,
        },
        "project": {
            "project_id": "11111111-1111-1111-1111-111111111111",
            "workflow_url": None,
            "workdir": "/nonexistent",
        },
    }


def test_figures_run_returns_503_when_runtime_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_EXEC_RUNTIME", "disabled")
    with TestClient(agent_main.app) as client:
        response = client.post("/figures/run", json=_figure_run_body())

    assert response.status_code == 503
    assert response.json()["detail"] == "Code execution is disabled on this instance"


def test_figures_run_maps_executor_error_to_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Admission exhaustion (or any other ExecutorError) is a retryable
    service condition, not a 500, mirroring tools._run_exec's own mapping."""
    monkeypatch.setenv("AGENT_EXEC_RUNTIME", "unsafe-process")

    async def failing_run_figure_script(*args: Any, **kwargs: Any) -> Any:
        raise VmBusyError("no VM slot available, try again shortly")

    monkeypatch.setattr(agent_main, "run_figure_script", failing_run_figure_script)

    with TestClient(agent_main.app) as client:
        response = client.post("/figures/run", json=_figure_run_body())

    assert response.status_code == 503
    assert response.json()["detail"] == "no VM slot available, try again shortly"


class _StageRecordingExecutor:
    """Records what run was handed and writes nothing anywhere."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def run(self, argv: list[str], cwd: Path, *args: Any, **kwargs: Any) -> Any:
        from agent.executor import ExecResult

        self.calls.append(
            {"argv": argv, "cwd": cwd, "stage": dict(kwargs.get("stage") or {})}
        )
        return ExecResult(
            stdout="", stderr="", exit_code=0, truncated=False, timed_out=False
        )


async def test_figure_script_is_staged_and_the_workdir_stays_untouched(
    tmp_path: Path,
) -> None:
    """The agent process writes nothing into the project tree: the script
    reaches the run via `stage` and, with an executor that writes nothing,
    the workdir is unchanged afterwards."""
    recorder = _StageRecordingExecutor()

    await run_figure_script(
        recorder,
        script="print('fig')",
        exec_config=_exec_config(),
        project=_project(tmp_path),
    )

    [call] = recorder.calls
    assert list(call["stage"].values()) == ["print('fig')"]
    assert all(rel.startswith(".pypsa-app/") for rel in call["stage"])
    assert list(tmp_path.rglob("*")) == []  # noqa: ASYNC240 cheap test-dir scan
