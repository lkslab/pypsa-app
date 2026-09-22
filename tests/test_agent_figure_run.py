"""run_figure_script: the sandboxed figure-script runner, seamed through
LocalExecutor and a real python3 (mirrors tests/test_agent_executor.py's
seam), plus the POST /figures/run route's disabled-runtime refusal."""

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import agent.main as agent_main
from agent.executor import LocalExecutor
from agent.figure_run import FIGURE_JSON_MAX_BYTES, run_figure_script
from agent.schemas import ExecConfig, ProjectDirInfo


def _exec_config(**overrides: Any) -> ExecConfig:
    values: dict[str, Any] = {
        "python": sys.executable,
        "timeout": 10,
        "output_cap": 65536,
        "default_repo_url": "http://repo",
        "dryrun_timeout": 300,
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
