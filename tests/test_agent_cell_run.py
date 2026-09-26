"""run_cells: the IPython cell driver seamed through LocalExecutor and a
real python3 (three-cell fixture: print, matplotlib figure, ZeroDivisionError),
plus the POST /cells/run route's NDJSON stream and disabled-runtime refusal."""

import asyncio
import hashlib
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import agent.main as agent_main
from agent.cell_run import CellSpec, run_cells
from agent.executor import LocalExecutor, SandboxBusyError
from agent.schemas import ExecConfig, ProjectDirInfo, ProjectNetworkInfo

PRINT_CODE = "print('hi')"
FIGURE_CODE = (
    "import matplotlib.pyplot as plt\n"
    "fig, ax = plt.subplots()\n"
    "_ = ax.plot([1, 2, 3])\n"
)
ERROR_CODE = "1 / 0"
AFTER_ERROR_CODE = "print('should not run')"


def _hash(code: str) -> str:
    return hashlib.sha256(code.rstrip("\n").encode()).hexdigest()


def _cell(index: int, code: str) -> CellSpec:
    return CellSpec(index=index, hash=_hash(code), code=code)


def _exec_config(**overrides: Any) -> ExecConfig:
    values: dict[str, Any] = {
        "python": sys.executable,
        "timeout": 30,
        "output_cap": 8 * 1024 * 1024,
        "default_repo_url": "http://repo",
        "dryrun_timeout": 300,
    }
    values.update(overrides)
    return ExecConfig(**values)


def _project(workdir: Path, **overrides: Any) -> ProjectDirInfo:
    values: dict[str, Any] = {"project_id": "p1", "workdir": str(workdir)}
    values.update(overrides)
    return ProjectDirInfo(**values)


async def _collect(
    executor: Any, *, cells: list[CellSpec], project: ProjectDirInfo
) -> list[dict]:
    return [
        event
        async for event in run_cells(
            executor, cells=cells, exec_config=_exec_config(), project=project
        )
    ]


async def test_three_cell_fixture_prints_figures_then_stops_on_error(
    tmp_path: Path,
) -> None:
    cells = [_cell(0, PRINT_CODE), _cell(1, FIGURE_CODE), _cell(2, ERROR_CODE)]

    events = await _collect(LocalExecutor(), cells=cells, project=_project(tmp_path))

    assert [e["event"] for e in events] == ["cell", "cell", "cell", "end"]
    cell0, cell1, cell2, end = events

    assert cell0["ok"] is True
    assert cell0["index"] == 0
    assert cell0["hash"] == _hash(PRINT_CODE)
    assert any(
        o["output_type"] == "stream" and "hi" in o["text"] for o in cell0["outputs"]
    )

    assert cell1["ok"] is True
    assert any(
        o["output_type"] == "display_data" and "image/png" in o["data"]
        for o in cell1["outputs"]
    )

    assert cell2["ok"] is False
    error_outputs = [o for o in cell2["outputs"] if o["output_type"] == "error"]
    assert len(error_outputs) == 1
    assert error_outputs[0]["ename"] == "ZeroDivisionError"

    assert end == {"event": "end", "outcome": "error", "detail": None}


async def test_two_good_cells_end_done(tmp_path: Path) -> None:
    cells = [_cell(0, PRINT_CODE), _cell(1, "1 + 1")]

    events = await _collect(LocalExecutor(), cells=cells, project=_project(tmp_path))

    assert events[-1] == {"event": "end", "outcome": "done", "detail": None}
    assert all(e["ok"] for e in events if e["event"] == "cell")


async def test_expression_cell_yields_execute_result(tmp_path: Path) -> None:
    cells = [_cell(0, "1 + 1")]

    events = await _collect(LocalExecutor(), cells=cells, project=_project(tmp_path))

    cell0 = events[0]
    execute_results = [
        o for o in cell0["outputs"] if o["output_type"] == "execute_result"
    ]
    assert len(execute_results) == 1
    assert execute_results[0]["data"]["text/plain"] == "2"


async def test_networks_are_available_in_user_namespace(tmp_path: Path) -> None:
    project = _project(
        tmp_path,
        networks=[
            ProjectNetworkInfo(id="n1", name="base", record_path="/data/base.nc")
        ],
    )
    cells = [_cell(0, "print(networks['base'])")]

    events = await _collect(LocalExecutor(), cells=cells, project=project)

    cell0 = events[0]
    stream = next(o for o in cell0["outputs"] if o["output_type"] == "stream")
    assert "/data/base.nc" in stream["text"]


async def test_run_stops_at_first_error(tmp_path: Path) -> None:
    cells = [_cell(0, ERROR_CODE), _cell(1, AFTER_ERROR_CODE)]

    events = await _collect(LocalExecutor(), cells=cells, project=_project(tmp_path))

    cell_events = [e for e in events if e["event"] == "cell"]
    assert len(cell_events) == 1
    assert cell_events[0]["index"] == 0
    assert events[-1]["outcome"] == "error"


async def test_mid_stream_cancel_kills_the_child_process(tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    write_pid_code = (
        "import os\n"
        f"with open({str(pidfile)!r}, 'w') as f:\n"
        "    f.write(str(os.getpid()))\n"
    )
    sleep_code = "import time\ntime.sleep(30)\n"
    cells = [_cell(0, write_pid_code), _cell(1, sleep_code)]

    async def consume() -> None:
        async for _event in run_cells(
            LocalExecutor(),
            cells=cells,
            exec_config=_exec_config(timeout=60),
            project=_project(tmp_path),
        ):
            pass

    task = asyncio.create_task(consume())

    def _pid_written() -> int | None:
        if pidfile.exists():
            text = pidfile.read_text().strip()
            if text:
                return int(text)
        return None

    deadline = asyncio.get_event_loop().time() + 10
    pid = None
    while asyncio.get_event_loop().time() < deadline:
        pid = _pid_written()
        if pid is not None:
            break
        await asyncio.sleep(0.1)
    assert pid is not None

    # Give the first cell's event a moment to actually arrive before cancelling.
    await asyncio.sleep(0.2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    async def _dead() -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return False

    dead_deadline = asyncio.get_event_loop().time() + 10
    dead = False
    while asyncio.get_event_loop().time() < dead_deadline:
        if await _dead():
            dead = True
            break
        await asyncio.sleep(0.1)
    assert dead


def _cells_run_body() -> dict[str, Any]:
    return {
        "user_id": "u1",
        "cells": [{"index": 0, "hash": _hash(PRINT_CODE), "code": PRINT_CODE}],
        "exec": {
            "python": sys.executable,
            "timeout": 30,
            "output_cap": 8 * 1024 * 1024,
            "default_repo_url": "http://repo",
            "dryrun_timeout": 300,
        },
        "project": {
            "project_id": "11111111-1111-1111-1111-111111111111",
            "workflow_url": None,
            "workdir": "/nonexistent",
        },
    }


def test_cells_run_streams_ndjson(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_EXEC_RUNTIME", "unsafe-process")
    body = _cells_run_body()
    body["project"]["workdir"] = str(tmp_path)

    with TestClient(agent_main.app) as client:
        response = client.post("/cells/run", json=body)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    lines = [line for line in response.text.splitlines() if line]
    assert len(lines) >= 2


def test_cells_run_returns_503_when_runtime_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_EXEC_RUNTIME", "disabled")
    with TestClient(agent_main.app) as client:
        response = client.post("/cells/run", json=_cells_run_body())

    assert response.status_code == 503
    assert response.json()["detail"] == "Code execution is disabled on this instance"


def test_cells_run_maps_executor_error_to_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_EXEC_RUNTIME", "unsafe-process")

    async def failing_run_cells(*args: Any, **kwargs: Any) -> Any:
        raise SandboxBusyError("no sandbox slot available, try again shortly")
        yield  # pragma: no cover, unreachable: makes this an async generator

    monkeypatch.setattr(agent_main, "run_cells", failing_run_cells)

    with TestClient(agent_main.app) as client:
        response = client.post("/cells/run", json=_cells_run_body())

    assert response.status_code == 503
    assert response.json()["detail"] == "no sandbox slot available, try again shortly"
