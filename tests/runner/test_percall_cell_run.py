"""run_cells: the IPython cell driver seamed through LocalExecutor and a
real python3 (three-cell fixture: print, matplotlib figure, ZeroDivisionError),
plus the POST /cells/run route's NDJSON stream and disabled-runtime refusal."""

import asyncio
import hashlib
import json
import os
import sys
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import agent.main as agent_main
from runner.percall.cell_run import _TRUNCATED_DETAIL, CellSpec, run_cells
from runner.percall.executor import ExecResult, LocalExecutor, VmBusyError
from runner.percall.models import ExecConfig, ExecProject, ProjectNetworkInfo
from tests.helpers.waiting import wait_for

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
        "report_run_timeout": 30,
    }
    values.update(overrides)
    return ExecConfig(**values)


def _project(workdir: Path, **overrides: Any) -> ExecProject:
    values: dict[str, Any] = {"project_id": "p1", "workdir": str(workdir)}
    values.update(overrides)
    return ExecProject(**values)


def _cell_events(events: list[dict]) -> list[dict]:
    return [e for e in events if e["event"] == "cell"]


async def _collect(
    executor: Any, *, cells: list[CellSpec], project: ExecProject, **overrides: Any
) -> list[dict]:
    return [
        event
        async for event in run_cells(
            executor,
            cells=cells,
            exec_config=_exec_config(**overrides),
            project=project,
        )
    ]


class _BareIntLineExecutor:
    """A stub `Executor` whose stream emits a bare-int NDJSON line ahead of
    its terminal `ExecResult`, standing in for a driver line that isn't a
    JSON object - without needing a real subprocess to produce one."""

    async def run(self, *args: Any, **kwargs: Any) -> ExecResult:
        raise NotImplementedError

    async def stream(self, *args: Any, **kwargs: Any) -> Any:
        yield "1"
        yield ExecResult(
            stdout="", stderr="", exit_code=0, truncated=False, timed_out=False
        )


async def test_three_cell_fixture_prints_figures_then_stops_on_error(
    tmp_path: Path,
) -> None:
    cells = [_cell(0, PRINT_CODE), _cell(1, FIGURE_CODE), _cell(2, ERROR_CODE)]

    events = await _collect(LocalExecutor(), cells=cells, project=_project(tmp_path))

    assert [e["event"] for e in events] == [
        "started",
        "cell",
        "started",
        "cell",
        "started",
        "cell",
        "end",
    ]
    cell0, cell1, cell2 = _cell_events(events)
    end = events[-1]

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


async def test_each_cell_is_announced_before_it_runs(tmp_path: Path) -> None:
    cells = [_cell(0, PRINT_CODE), _cell(1, "1 + 1")]

    events = await _collect(LocalExecutor(), cells=cells, project=_project(tmp_path))

    assert [(e["event"], e.get("index")) for e in events] == [
        ("started", 0),
        ("cell", 0),
        ("started", 1),
        ("cell", 1),
        ("end", None),
    ]
    assert events[0] == {"event": "started", "index": 0, "hash": _hash(PRINT_CODE)}
    assert events[2] == {"event": "started", "index": 1, "hash": _hash("1 + 1")}
    assert events[-1] == {"event": "end", "outcome": "done", "detail": None}


async def test_non_plotting_run_never_imports_pyplot(tmp_path: Path) -> None:
    probe = "import sys\nprint('matplotlib.pyplot' in sys.modules)"
    cells = [_cell(0, PRINT_CODE), _cell(1, probe)]

    events = await _collect(LocalExecutor(), cells=cells, project=_project(tmp_path))

    cell1 = _cell_events(events)[1]
    stream = next(o for o in cell1["outputs"] if o["output_type"] == "stream")
    assert stream["text"].strip() == "False"


async def test_expression_cell_yields_execute_result(tmp_path: Path) -> None:
    cells = [_cell(0, "1 + 1")]

    events = await _collect(LocalExecutor(), cells=cells, project=_project(tmp_path))

    cell0 = _cell_events(events)[0]
    execute_results = [
        o for o in cell0["outputs"] if o["output_type"] == "execute_result"
    ]
    assert len(execute_results) == 1
    assert execute_results[0]["data"]["text/plain"] == "2"


async def test_networks_are_available_in_user_namespace_keyed_by_path(
    tmp_path: Path,
) -> None:
    project = _project(
        tmp_path,
        networks=[
            ProjectNetworkInfo(
                path="results/base.record",
                name="base",
                record_path="/data/base.nc",
            )
        ],
    )
    cells = [_cell(0, "print(networks['results/base.record'])")]

    events = await _collect(LocalExecutor(), cells=cells, project=project)

    cell0 = _cell_events(events)[0]
    stream = next(o for o in cell0["outputs"] if o["output_type"] == "stream")
    assert "/data/base.nc" in stream["text"]


async def test_run_stops_at_first_error(tmp_path: Path) -> None:
    cells = [_cell(0, ERROR_CODE), _cell(1, AFTER_ERROR_CODE)]

    events = await _collect(LocalExecutor(), cells=cells, project=_project(tmp_path))

    cell_events = [e for e in events if e["event"] == "cell"]
    assert len(cell_events) == 1
    assert cell_events[0]["index"] == 0
    assert events[-1]["outcome"] == "error"


async def test_raw_fd1_write_does_not_corrupt_the_ndjson_stream(
    tmp_path: Path,
) -> None:
    """A cell writing straight to the raw fd 1 (bypassing `sys.stdout`, so
    `capture_output` never sees it) must not splice into the protocol
    stream: the next cell's own NDJSON line still has to parse."""
    raw_write_code = "import os\nos.write(1, b'partial')\n"
    cells = [_cell(0, raw_write_code), _cell(1, PRINT_CODE)]

    events = await _collect(LocalExecutor(), cells=cells, project=_project(tmp_path))

    assert [e["event"] for e in events] == [
        "started",
        "cell",
        "started",
        "cell",
        "end",
    ]
    cell0, cell1 = _cell_events(events)
    assert cell0["ok"] is True
    assert cell1["ok"] is True
    assert cell1["index"] == 1
    assert events[-1] == {"event": "end", "outcome": "done", "detail": None}


async def test_subprocess_inheriting_fd1_does_not_corrupt_the_ndjson_stream(
    tmp_path: Path,
) -> None:
    """A subprocess a cell launches inherits fd 1 by default; it must land
    on the stderr side (post-dup2), not splice into the protocol stream.

    Pins the fd-1 dup2 redirect, not `cell_driver._write_full`: dup2 remaps
    the descriptor itself, not just `sys.stdout`, so a subprocess's raw
    write to its inherited fd 1 follows fd 1 wherever it now points too.
    """
    subprocess_code = "import subprocess\nsubprocess.run(['printf', 'partial'])\n"
    cells = [_cell(0, subprocess_code), _cell(1, PRINT_CODE)]

    events = await _collect(LocalExecutor(), cells=cells, project=_project(tmp_path))

    assert [e["event"] for e in events] == [
        "started",
        "cell",
        "started",
        "cell",
        "end",
    ]
    assert events[-1] == {"event": "end", "outcome": "done", "detail": None}


async def test_bare_int_line_is_skipped_not_a_crash(tmp_path: Path) -> None:
    """`json.loads` on a driver line can return a non-dict (`json.loads("1")`
    is `1`); `parsed.get("ok")` would raise AttributeError on that. It must
    instead be treated like a malformed line: logged, skipped, and counted
    as a missing report."""
    cells = [_cell(0, PRINT_CODE)]

    events = [
        event
        async for event in run_cells(
            _BareIntLineExecutor(),
            cells=cells,
            exec_config=_exec_config(),
            project=_project(tmp_path),
        )
    ]

    assert [e["event"] for e in events] == ["end"]
    assert events[-1]["outcome"] == "error"


async def test_os_exit_zero_reports_error_not_done(tmp_path: Path) -> None:
    """A cell that tears the whole process down (`os._exit(0)`) never gets
    to write its NDJSON line - zero cell events for one requested cell must
    not read as `done`."""
    cells = [_cell(0, "import os\nos._exit(0)\n")]

    events = await _collect(LocalExecutor(), cells=cells, project=_project(tmp_path))

    assert not any(e["event"] == "cell" for e in events)
    assert events[-1]["outcome"] == "error"


async def test_syntax_error_cell_yields_clean_error_no_ansi(tmp_path: Path) -> None:
    bad_code = "def f(:\n    pass\n"
    cells = [_cell(0, bad_code)]

    events = await _collect(LocalExecutor(), cells=cells, project=_project(tmp_path))

    cell0 = _cell_events(events)[0]
    assert cell0["ok"] is False
    error_outputs = [o for o in cell0["outputs"] if o["output_type"] == "error"]
    assert len(error_outputs) == 1
    assert "SyntaxError" in error_outputs[0]["ename"]
    for output in cell0["outputs"]:
        if output["output_type"] == "stream":
            assert "\x1b[" not in output["text"]
    assert events[-1]["outcome"] == "error"


async def test_history_disabled_creates_no_sqlite_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    home.mkdir()
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.setenv("HOME", str(home))

    report_ipython_dir_code = "import os\nprint(os.environ['IPYTHONDIR'])"
    events = await _collect(
        LocalExecutor(),
        cells=[_cell(0, PRINT_CODE), _cell(1, report_ipython_dir_code)],
        project=_project(workdir),
    )

    assert events[-1]["outcome"] == "done"
    assert list(home.rglob("*.sqlite")) == []
    assert not (home / ".ipython").exists()

    # The driver's own `atexit` cleanup must have already removed its
    # mkdtemp'd IPYTHONDIR by the time the subprocess (and so this run) has
    # finished -- otherwise a long-lived agent container leaks one such
    # directory per run.
    cell1 = next(e for e in events if e.get("event") == "cell" and e["index"] == 1)
    stream = next(o for o in cell1["outputs"] if o["output_type"] == "stream")
    ipython_dir = stream["text"].strip()
    assert ipython_dir
    assert not await asyncio.to_thread(Path(ipython_dir).exists)


async def test_execute_result_repr_is_not_formatted_twice(tmp_path: Path) -> None:
    """A repr with a side effect (here, a counter) must run exactly once:
    formatting the execute_result a second time after the capture window
    closed both duplicates the side effect and, before fd separation, could
    print straight into the protocol stream."""
    define_code = (
        "class R:\n"
        "    calls = 0\n"
        "    def __repr__(self):\n"
        "        R.calls += 1\n"
        "        return 'R()'\n"
        "R()\n"
    )
    cells = [_cell(0, define_code), _cell(1, "print(R.calls)")]

    events = await _collect(LocalExecutor(), cells=cells, project=_project(tmp_path))

    cell1 = _cell_events(events)[1]
    stream = next(o for o in cell1["outputs"] if o["output_type"] == "stream")
    assert stream["text"].strip() == "1"


async def test_truncated_stderr_with_all_cells_ok_still_reports_done(
    tmp_path: Path,
) -> None:
    """A cell writing straight to fd 2 (bypassing capture, so it counts
    against the executor's own output cap) trips `ExecResult.truncated` even
    though the cell reported in fine; that must not be misreported as a
    cap-exceeded error."""
    code = "import os\nos.write(2, b'e' * 500)\nprint('done')\n"
    cells = [_cell(0, code)]

    events = await _collect(
        LocalExecutor(), cells=cells, project=_project(tmp_path), output_cap=10
    )

    assert _cell_events(events)[0]["ok"] is True
    assert events[-1] == {"event": "end", "outcome": "done", "detail": None}


async def test_truncated_stderr_with_missing_cell_reports_stderr_tail(
    tmp_path: Path,
) -> None:
    """A stderr-only output cap (`ExecResult.truncated` but not
    `line_truncated`) is not a driver protocol problem, so a missing cell
    report here still falls through to the normal stderr-tail/missing-report
    detail rather than the cap message."""
    code = "import os\nos.write(2, b'e' * 500)\nos._exit(1)\n"
    cells = [_cell(0, code)]

    events = await _collect(
        LocalExecutor(), cells=cells, project=_project(tmp_path), output_cap=10
    )

    assert events[-1]["outcome"] == "error"
    assert events[-1]["detail"] != _TRUNCATED_DETAIL
    assert events[-1]["detail"] == "e" * 10


class _LineTruncatedExecutor:
    """A stub `Executor` whose stream ends immediately on a
    `line_truncated=True` `ExecResult`, standing in for a real per-line or
    backlog cap kill without needing an oversized line to trip it for real."""

    async def run(self, *args: Any, **kwargs: Any) -> ExecResult:
        raise NotImplementedError

    async def stream(self, *args: Any, **kwargs: Any) -> Any:
        yield ExecResult(
            stdout="",
            stderr="",
            exit_code=-1,
            truncated=True,
            timed_out=False,
            line_truncated=True,
        )


async def test_line_truncated_with_missing_cell_reports_cap_detail(
    tmp_path: Path,
) -> None:
    """A genuine per-line/backlog cap kill (`line_truncated=True`) is a
    driver protocol problem, so a missing cell report here does get the cap
    detail - the counterpart the stderr-only case above must not reach."""
    cells = [_cell(0, PRINT_CODE)]

    events = [
        event
        async for event in run_cells(
            _LineTruncatedExecutor(),
            cells=cells,
            exec_config=_exec_config(),
            project=_project(tmp_path),
        )
    ]

    assert events == [{"event": "end", "outcome": "error", "detail": _TRUNCATED_DETAIL}]


async def test_mid_stream_cancel_kills_the_child_process(tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    write_pid_code = (
        "import os\n"
        f"with open({str(pidfile)!r}, 'w') as f:\n"
        "    f.write(str(os.getpid()))\n"
    )
    sleep_code = "import time\ntime.sleep(30)\n"
    cells = [_cell(0, write_pid_code), _cell(1, sleep_code)]

    gen = run_cells(
        LocalExecutor(),
        cells=cells,
        exec_config=_exec_config(report_run_timeout=60),
        project=_project(tmp_path),
    )

    # Cell 0 has fully run (and so already written the pid file) by the time
    # its `cell` event reaches us - consuming it is what puts us "mid-stream",
    # with cell 1's 30 s sleep next, no sleep needed to get there.
    assert (await anext(gen))["event"] == "started"
    first_event = await anext(gen)
    assert first_event["event"] == "cell"
    assert first_event["ok"] is True

    def _pid_written() -> int | None:
        if pidfile.exists():
            text = pidfile.read_text().strip()
            if text:
                return int(text)
        return None

    pid = wait_for(_pid_written, timeout=5, message="child never wrote its pid file")

    async def consume_rest() -> None:
        async for _event in gen:
            pass

    task = asyncio.create_task(consume_rest())
    # Let cell 1 actually start running the child before cancelling it.
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    def _dead() -> bool | None:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return None

    wait_for(_dead, timeout=10, message="child still alive after cancel")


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
            "report_run_timeout": 30,
        },
        "project": {
            "project_id": "11111111-1111-1111-1111-111111111111",
            "workdir": "/nonexistent",
        },
    }


def test_cells_run_streams_ndjson(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENT_EXEC_RUNTIME", "unsafe-process")
    body = _cells_run_body()
    body["project"]["workdir"] = str(tmp_path)

    with TestClient(agent_main.create_app()) as client:
        response = client.post("/cells/run", json=body)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/x-ndjson")
    events = [json.loads(line) for line in response.text.splitlines() if line]
    assert [e["event"] for e in events] == ["started", "cell", "end"]
    assert events[0] == {"event": "started", "index": 0, "hash": _hash(PRINT_CODE)}
    assert events[1]["ok"] is True
    assert events[-1] == {"event": "end", "outcome": "done", "detail": None}


def test_cells_run_returns_503_when_runtime_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_EXEC_RUNTIME", "disabled")
    with TestClient(agent_main.create_app()) as client:
        response = client.post("/cells/run", json=_cells_run_body())

    assert response.status_code == 503
    assert response.json()["detail"] == "Code execution is disabled on this instance"


def test_cells_run_maps_executor_error_to_503(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AGENT_EXEC_RUNTIME", "unsafe-process")

    async def failing_run_cells(*args: Any, **kwargs: Any) -> Any:
        raise VmBusyError("no VM slot available, try again shortly")
        yield  # pragma: no cover, unreachable: makes this an async generator

    monkeypatch.setattr(agent_main, "run_cells", failing_run_cells)

    with TestClient(agent_main.create_app()) as client:
        response = client.post("/cells/run", json=_cells_run_body())

    assert response.status_code == 503
    assert response.json()["detail"] == "no VM slot available, try again shortly"


# ---------------------------------------------------------------------------
# `_prime`: the priming advance raced against a client disconnect. The real
# disconnect race needs an ASGI connection actually dropped mid-request,
# which the synchronous `TestClient` has no seam for; `test_cells_run_streams_
# ndjson` above already pins the non-disconnect path end to end through the
# route, so this exercises `_prime` itself directly for both branches of the
# race.
# ---------------------------------------------------------------------------


class _FakeRequest:
    def __init__(self, *, disconnected: bool) -> None:
        self._disconnected = disconnected

    async def is_disconnected(self) -> bool:
        return self._disconnected


async def test_prime_returns_first_line_when_client_still_connected() -> None:
    async def lines() -> AsyncGenerator[str]:
        yield "line-0"

    result = await agent_main._prime(lines(), _FakeRequest(disconnected=False))  # type: ignore[arg-type]

    assert result == "line-0"


async def test_prime_cancels_and_closes_the_generator_on_disconnect() -> None:
    closed = False
    never = asyncio.Event()

    async def lines() -> AsyncGenerator[str]:
        nonlocal closed
        try:
            await never.wait()
            yield "unreachable"  # pragma: no cover, never advances past the wait
        finally:
            closed = True

    result = await agent_main._prime(lines(), _FakeRequest(disconnected=True))  # type: ignore[arg-type]

    assert result is None
    assert closed is True


class _StageRecordingExecutor:
    """Records what stream was handed and writes nothing anywhere."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def run(self, *args: Any, **kwargs: Any) -> ExecResult:
        raise NotImplementedError

    async def stream(
        self, argv: list[str], cwd: Path, *args: Any, **kwargs: Any
    ) -> Any:
        self.calls.append(
            {"argv": argv, "cwd": cwd, "stage": dict(kwargs.get("stage") or {})}
        )
        yield ExecResult(
            stdout="", stderr="", exit_code=0, truncated=False, timed_out=False
        )


async def test_cell_driver_and_input_are_staged_and_the_workdir_stays_untouched(
    tmp_path: Path,
) -> None:
    """The driver source and the cells' JSON reach the run via `stage`; with
    an executor that writes nothing, the workdir is unchanged afterwards."""
    recorder = _StageRecordingExecutor()

    await _collect(recorder, cells=[_cell(0, PRINT_CODE)], project=_project(tmp_path))

    [call] = recorder.calls
    staged = call["stage"]
    assert len(staged) == 2
    assert all(rel.startswith(".pypsa-app/") for rel in staged)
    contents = list(staged.values())
    assert any("cells" in text for text in contents)  # the driver's input JSON
    assert any("def " in text for text in contents)  # the driver source itself
    assert list(tmp_path.rglob("*")) == []
