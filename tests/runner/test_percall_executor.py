"""Behavioral tests for the local subprocess executor."""

import asyncio
import contextlib
import os
import signal
import sys
import time
from pathlib import Path

import pytest

from runner.errors import (
    ExecutorError,
    VmBusyError,
    VmStartError,
    WorkdirReadonlyError,
    WriteRefusedError,
)
from runner.percall.executor import (
    STREAM_LINE_CAP,
    ExecResult,
    LocalExecutor,
    decode_capped,
    stage_path,
    workdir_lock,
)
from runner.percall.policy import MountPolicy
from tests.helpers.procs import pid_alive
from tests.helpers.waiting import async_wait_for, wait_for


def test_decode_capped_returns_text_and_truncated_flag() -> None:
    text, truncated = decode_capped(bytearray(b"abcdef"), output_cap=3)
    assert text == "abc"
    assert truncated is True


def test_decode_capped_not_truncated_when_under_cap() -> None:
    text, truncated = decode_capped(bytearray(b"hi"), output_cap=10)
    assert text == "hi"
    assert truncated is False


async def test_workdir_lock_returns_the_same_lock_for_the_same_path(
    tmp_path: Path,
) -> None:
    lock_a = workdir_lock(tmp_path)
    lock_b = workdir_lock(tmp_path)
    assert lock_a is lock_b


async def test_workdir_lock_returns_different_locks_for_different_paths(
    tmp_path: Path,
) -> None:
    lock_a = workdir_lock(tmp_path / "a")
    lock_b = workdir_lock(tmp_path / "b")
    assert lock_a is not lock_b


def test_executor_error_detail_is_the_model_facing_message() -> None:
    err = ExecutorError("something went wrong")
    assert err.detail == "something went wrong"


def test_vm_busy_and_start_errors_are_executor_errors() -> None:
    assert isinstance(VmBusyError("busy"), ExecutorError)
    assert isinstance(VmStartError("boom"), ExecutorError)
    assert VmBusyError("busy").detail == "busy"


async def test_captures_stdout_and_exit_code(tmp_path: Path) -> None:
    result = await LocalExecutor().run(
        [sys.executable, "-c", "print('hi')"], tmp_path, timeout=5, output_cap=1024
    )
    assert result.exit_code == 0
    assert result.stdout.strip() == "hi"
    assert not result.timed_out


async def test_nonzero_exit_code_reported(tmp_path: Path) -> None:
    result = await LocalExecutor().run(
        [sys.executable, "-c", "import sys; sys.exit(3)"],
        tmp_path,
        timeout=5,
        output_cap=1024,
    )
    assert result.exit_code == 3


async def test_stderr_captured_separately(tmp_path: Path) -> None:
    result = await LocalExecutor().run(
        [
            sys.executable,
            "-c",
            "import sys; print('out'); print('err', file=sys.stderr)",
        ],
        tmp_path,
        timeout=5,
        output_cap=1024,
    )
    assert result.stdout.strip() == "out"
    assert result.stderr.strip() == "err"


async def test_timeout_kills_child_and_returns_promptly(tmp_path: Path) -> None:
    # sleeps far past the 1s timeout so a regression that waits out the child
    # (instead of killing it) takes 300s and trips the CI job timeout, while a
    # correct kill still leaves 30x headroom over the ~1s kill path even on a
    # loaded runner
    start = time.monotonic()
    result = await LocalExecutor().run(
        [sys.executable, "-c", "import time; time.sleep(300)"],
        tmp_path,
        timeout=1,
        output_cap=1024,
    )
    elapsed = time.monotonic() - start
    assert result.timed_out
    assert result.exit_code == -1
    assert elapsed < 30


async def test_timeout_returns_partial_output_written_before_hang(
    tmp_path: Path,
) -> None:
    script = (
        "import sys, time\n"
        "sys.stdout.write('partial')\n"
        "sys.stdout.flush()\n"
        "time.sleep(10)\n"
    )
    result = await LocalExecutor().run(
        [sys.executable, "-c", script], tmp_path, timeout=1, output_cap=1024
    )
    assert result.timed_out
    assert result.stdout == "partial"


async def test_timeout_kills_process_group_including_grandchild(
    tmp_path: Path,
) -> None:
    pid_file = tmp_path / "grandchild.pid"
    script = (
        f"import os, time, sys\n"
        f"pid = os.fork()\n"
        f"if pid == 0:\n"
        f"    time.sleep(30)\n"
        f"    sys.exit(0)\n"
        f"with open(r'{pid_file}', 'w') as f:\n"
        f"    f.write(str(pid))\n"
        f"time.sleep(30)\n"
    )
    result = await LocalExecutor().run(
        [sys.executable, "-c", script], tmp_path, timeout=1, output_cap=1024
    )
    assert result.timed_out

    grandchild_pid = int(pid_file.read_text())

    await async_wait_for(
        lambda: not pid_alive(grandchild_pid) or None,
        timeout=3,
        message="grandchild still alive after process-group kill",
    )


async def test_returns_success_promptly_despite_escaped_grandchild_holding_pipe(
    tmp_path: Path,
) -> None:
    pid_file = tmp_path / "escapee.pid"
    sentinel_file = tmp_path / "sentinel"
    script = (
        "import os, sys, time\n"
        "print('SUCCESS')\n"
        "sys.stdout.flush()\n"
        "pid = os.fork()\n"
        "if pid == 0:\n"
        "    os.setsid()\n"
        f"    with open(r'{pid_file}', 'w') as f:\n"
        "        f.write(str(os.getpid()))\n"
        # bounded so a run() regression that actually waits on the pipe can't
        # hang the suite forever - the grandchild gives up on its own
        "    deadline = time.monotonic() + 30\n"
        f"    while not os.path.exists(r'{sentinel_file}'):\n"
        "        if time.monotonic() > deadline:\n"
        "            break\n"
        "        time.sleep(0.05)\n"
        "    sys.exit(0)\n"
        "sys.exit(0)\n"
    )
    try:
        # the grandchild is still blocked on the sentinel (which we only
        # create below) at this point, so a success return here proves run()
        # doesn't wait for it to release the pipe
        result = await LocalExecutor().run(
            [sys.executable, "-c", script], tmp_path, timeout=1, output_cap=1024
        )
        assert result.exit_code == 0
        assert not result.timed_out
        assert result.stdout.strip() == "SUCCESS"

        # the real proof: the grandchild must still be alive right here, before
        # we lift the sentinel below. If executor.py regressed to actually wait
        # on the pipe, the grandchild would already have hit its own 30s
        # deadline and exited, and this assert (not the ones above) catches it.
        grandchild_pid = wait_for(
            lambda: int(pid_file.read_text()) if pid_file.exists() else None,
            timeout=5,
            message="grandchild never wrote its pid file",
        )
        try:
            os.kill(grandchild_pid, 0)
        except ProcessLookupError:
            pytest.fail(
                "grandchild already exited - run() apparently waited on the pipe"
            )
    finally:
        sentinel_file.write_text("go")
        with contextlib.suppress(AssertionError):
            await async_wait_for(
                lambda: pid_file.exists() or None, timeout=1, interval=0.05
            )
        if pid_file.exists():
            with contextlib.suppress(ProcessLookupError, ValueError):
                os.kill(int(pid_file.read_text()), signal.SIGKILL)


async def test_oversized_output_truncated_per_stream(tmp_path: Path) -> None:
    cap = 100
    result = await LocalExecutor().run(
        [
            sys.executable,
            "-c",
            "import sys; sys.stdout.write('a' * 1000); sys.stderr.write('b' * 1000)",
        ],
        tmp_path,
        timeout=5,
        output_cap=cap,
    )
    assert result.truncated
    assert len(result.stdout.encode()) == cap
    assert len(result.stderr.encode()) == cap


async def test_output_exactly_at_cap_is_not_truncated(tmp_path: Path) -> None:
    cap = 1000
    result = await LocalExecutor().run(
        [sys.executable, "-c", f"import sys; sys.stdout.write('a' * {cap})"],
        tmp_path,
        timeout=5,
        output_cap=cap,
    )
    assert not result.truncated
    assert len(result.stdout.encode()) == cap


async def test_output_over_cap_by_multiple_chunks_is_truncated(tmp_path: Path) -> None:
    cap = 65536
    result = await LocalExecutor().run(
        [sys.executable, "-c", "import sys; sys.stdout.write('a' * 200000)"],
        tmp_path,
        timeout=5,
        output_cap=cap,
    )
    assert result.truncated
    assert len(result.stdout.encode()) == cap


async def test_same_cwd_runs_are_serialized(tmp_path: Path) -> None:
    marker = tmp_path / "marker.txt"
    marker.write_text("")
    executor = LocalExecutor()

    script = (
        f"import time\n"
        f"with open(r'{marker}', 'a') as f:\n"
        f"    f.write('A-start\\n')\n"
        f"    time.sleep(0.2)\n"
        f"    f.write('A-end\\n')\n"
    )
    script_b = script.replace("A-", "B-")

    await asyncio.gather(
        executor.run(
            [sys.executable, "-c", script], tmp_path, timeout=5, output_cap=1024
        ),
        executor.run(
            [sys.executable, "-c", script_b], tmp_path, timeout=5, output_cap=1024
        ),
    )

    lines = marker.read_text().splitlines()
    assert lines[:2] in (["A-start", "A-end"], ["B-start", "B-end"])
    assert lines[2:4] in (["A-start", "A-end"], ["B-start", "B-end"])
    assert lines[:2] != lines[2:4]


async def test_missing_binary_is_reported_not_raised(tmp_path: Path) -> None:
    executor = LocalExecutor()

    result = await executor.run(
        ["definitely-not-a-real-binary"], tmp_path, timeout=5, output_cap=1024
    )

    assert result.exit_code == -1
    assert result.stdout == ""
    assert result.stderr.startswith("could not start definitely-not-a-real-binary: ")
    assert result.timed_out is False


async def test_stream_reports_a_missing_binary_as_its_terminal_result(
    tmp_path: Path,
) -> None:
    executor = LocalExecutor()

    items = [
        item
        async for item in executor.stream(
            ["definitely-not-a-real-binary"], tmp_path, timeout=5, output_cap=1024
        )
    ]

    (result,) = items
    assert isinstance(result, ExecResult)
    assert result.exit_code == -1
    assert result.stderr.startswith("could not start definitely-not-a-real-binary: ")


async def test_stream_yields_lines_in_order_then_terminal_result(
    tmp_path: Path,
) -> None:
    items: list[str | ExecResult] = [
        item
        async for item in LocalExecutor().stream(
            [sys.executable, "-c", "print('a'); print('b'); print('c')"],
            tmp_path,
            timeout=5,
            output_cap=1024,
        )
    ]

    assert items[:-1] == ["a", "b", "c"]
    result = items[-1]
    assert isinstance(result, ExecResult)
    assert result.exit_code == 0
    assert not result.timed_out
    assert not result.truncated


async def test_stream_timeout_kills_child_and_returns_promptly(tmp_path: Path) -> None:
    start = time.monotonic()
    items: list[str | ExecResult] = [
        item
        async for item in LocalExecutor().stream(
            [sys.executable, "-c", "import time; time.sleep(300)"],
            tmp_path,
            timeout=1,
            output_cap=1024,
        )
    ]
    elapsed = time.monotonic() - start

    result = items[-1]
    assert isinstance(result, ExecResult)
    assert result.timed_out
    assert result.exit_code == -1
    assert elapsed < 30


async def test_stream_oversized_line_is_truncated_and_kills_run(tmp_path: Path) -> None:
    # no newline ever appears, so readline() trips the asyncio stream limit
    # before yielding any line at all
    script = (
        "import sys, time\n"
        f"sys.stdout.write('a' * ({STREAM_LINE_CAP} + 1000))\n"
        "sys.stdout.flush()\n"
        "time.sleep(30)\n"
    )
    items: list[str | ExecResult] = [
        item
        async for item in LocalExecutor().stream(
            [sys.executable, "-c", script], tmp_path, timeout=10, output_cap=1024
        )
    ]

    assert len(items) == 1
    result = items[0]
    assert isinstance(result, ExecResult)
    assert result.truncated
    assert result.exit_code == -1


async def test_stream_aclose_mid_stream_kills_process_group(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    script = (
        f"import os, sys, time\n"
        f"with open(r'{pid_file}', 'w') as f:\n"
        f"    f.write(str(os.getpid()))\n"
        f"print('line1')\n"
        f"sys.stdout.flush()\n"
        f"time.sleep(30)\n"
    )
    gen = LocalExecutor().stream(
        [sys.executable, "-c", script], tmp_path, timeout=10, output_cap=1024
    )
    first = await anext(gen)
    assert first == "line1"
    await gen.aclose()

    def is_dead() -> bool | None:
        try:
            os.kill(int(pid_file.read_text()), 0)
        except ProcessLookupError:
            return True
        return None

    wait_for(is_dead, timeout=5, message="child still alive after generator aclose")


async def test_stream_slow_consumer_of_fast_child_is_not_cancelled(
    tmp_path: Path,
) -> None:
    """A per-read deadline, not one timeout scope spanning every yield: a
    consumer that takes longer between reads than the deadline must see a
    terminal ExecResult, never a CancelledError raised into its own code.

    Time spent between yields still counts against the deadline (documented
    wall-clock choice), so the second read here would time out against a
    still-running child - the point of this test is that the child already
    exited by then, so its buffered tail is drained instead of the run being
    reported as timed out.
    """
    items: list[str | ExecResult] = []
    async for item in LocalExecutor().stream(
        [sys.executable, "-c", "print('a'); print('b')"],
        tmp_path,
        timeout=1,
        output_cap=1024,
    ):
        items.append(item)
        await asyncio.sleep(1.5)  # longer than the 1s deadline, on purpose

    assert items[:-1] == ["a", "b"]
    result = items[-1]
    assert isinstance(result, ExecResult)
    assert result.exit_code == 0
    assert not result.timed_out


async def test_stream_slow_consumer_drains_all_lines_of_fast_exited_child(
    tmp_path: Path,
) -> None:
    """Child prints three lines and exits immediately; the consumer paces
    slower than the deadline on every item. All three lines must still
    arrive and the terminal result must read as a normal finish, not a
    timeout."""
    items: list[str | ExecResult] = []
    async for item in LocalExecutor().stream(
        [sys.executable, "-c", "print('a'); print('b'); print('c')"],
        tmp_path,
        timeout=1,
        output_cap=1024,
    ):
        items.append(item)
        await asyncio.sleep(1.2)  # slower than the 1s deadline, on purpose

    assert items[:-1] == ["a", "b", "c"]
    result = items[-1]
    assert isinstance(result, ExecResult)
    assert result.exit_code == 0
    assert not result.timed_out


async def test_stream_matches_run_when_grandchild_outlives_exited_child(
    tmp_path: Path,
) -> None:
    """The shell child exits almost immediately after backgrounding a
    grandchild that keeps the stdout pipe open well past the deadline.
    `run()` already reports this as a clean finish since it keys off the
    child's own returncode, not pipe EOF; `stream()` must match."""
    argv = ["sh", "-c", "sleep 4 & echo done"]
    run_result = await LocalExecutor().run(argv, tmp_path, timeout=2, output_cap=1024)
    assert run_result.exit_code == 0
    assert not run_result.timed_out

    items: list[str | ExecResult] = [
        item
        async for item in LocalExecutor().stream(
            argv, tmp_path, timeout=2, output_cap=1024
        )
    ]
    result = items[-1]
    assert isinstance(result, ExecResult)
    assert result.exit_code == 0
    assert not result.timed_out


async def test_stream_chatty_grandchild_is_bounded_and_killed(tmp_path: Path) -> None:
    """A grandchild that keeps writing faster than `_DRAIN_TIMEOUT` must not
    hold the drain open forever: it used to, since each read got a fresh
    bound instead of one absolute cutoff for the whole drain. The stream must
    still end within a few seconds and the grandchild must actually be dead
    afterwards.

    The shell child itself exits almost immediately (`exit 0`) after
    backgrounding the loop, so by the time the deadline hits, `timed_out`
    reads false - matching what `run()` reports for the same command; only
    the still-running grandchild gets killed. `echo $$` inside `( ... )`
    would capture the *parent* shell's pid, not the subshell actually running
    the loop, so the pid file is written from an `exec`'d subshell whose `$$`
    is its own.
    """
    pid_file = tmp_path / "grandchild.pid"
    loop_cmd = f"echo $$ > {pid_file}; while true; do echo x; sleep 0.2; done"
    argv = ["sh", "-c", f"(exec sh -c '{loop_cmd}') & exit 0"]

    start = time.monotonic()
    items: list[str | ExecResult] = [
        item
        async for item in LocalExecutor().stream(
            argv, tmp_path, timeout=1, output_cap=1024
        )
    ]
    elapsed = time.monotonic() - start

    assert elapsed < 10
    result = items[-1]
    assert isinstance(result, ExecResult)
    assert not result.timed_out
    assert result.exit_code == 0

    def is_dead() -> bool | None:
        try:
            pid = int(pid_file.read_text())
        except (ValueError, FileNotFoundError):
            return True
        return not pid_alive(pid) or None

    wait_for(is_dead, timeout=5, message="grandchild still alive after drain cutoff")


async def test_stream_overrunning_child_with_slow_consumer_times_out_cleanly(
    tmp_path: Path,
) -> None:
    """Same shape as above but the child itself also runs well past the
    deadline: still ends in a terminal `timed_out=True` result, never a
    CancelledError into the consumer."""
    items: list[str | ExecResult] = []
    async for item in LocalExecutor().stream(
        [sys.executable, "-c", "print('line'); import time; time.sleep(300)"],
        tmp_path,
        timeout=1,
        output_cap=1024,
    ):
        items.append(item)
        await asyncio.sleep(1.5)  # slower than the deadline too

    result = items[-1]
    assert isinstance(result, ExecResult)
    assert result.timed_out
    assert result.exit_code == -1


async def test_stream_yields_final_line_with_no_trailing_newline(
    tmp_path: Path,
) -> None:
    items: list[str | ExecResult] = [
        item
        async for item in LocalExecutor().stream(
            [sys.executable, "-c", "import sys; sys.stdout.write('no-newline')"],
            tmp_path,
            timeout=5,
            output_cap=1024,
        )
    ]

    assert items[:-1] == ["no-newline"]
    result = items[-1]
    assert isinstance(result, ExecResult)
    assert result.exit_code == 0
    assert not result.timed_out


async def test_stream_does_not_kill_early_when_stdout_closes_before_deadline(
    tmp_path: Path,
) -> None:
    """Regression for killing ~_DRAIN_TIMEOUT after stdout EOF regardless of
    how much of the deadline is left: a command that closes stdout and keeps
    working must be allowed to run out its own timeout, not the drain bound."""
    items: list[str | ExecResult] = [
        item
        async for item in LocalExecutor().stream(
            ["sh", "-c", "echo hi; exec 1>/dev/null; sleep 2; exit 3"],
            tmp_path,
            timeout=30,
            output_cap=1024,
        )
    ]

    assert items[:-1] == ["hi"]
    result = items[-1]
    assert isinstance(result, ExecResult)
    assert result.exit_code == 3
    assert not result.timed_out


async def test_stream_stderr_collects_into_terminal_result_capped(
    tmp_path: Path,
) -> None:
    cap = 100
    items: list[str | ExecResult] = [
        item
        async for item in LocalExecutor().stream(
            [
                sys.executable,
                "-c",
                "import sys; print('out'); sys.stderr.write('b' * 1000)",
            ],
            tmp_path,
            timeout=5,
            output_cap=cap,
        )
    ]

    lines = [item for item in items if isinstance(item, str)]
    result = items[-1]
    assert lines == ["out"]
    assert isinstance(result, ExecResult)
    assert result.stdout == ""
    assert len(result.stderr.encode()) == cap
    assert result.truncated


async def test_readonly_paths_are_accepted_and_ignored(tmp_path: Path) -> None:
    """Host paths are readable as-is, the policy being accepted only for the shared protocol."""
    record_dir = tmp_path / "record"
    record_dir.mkdir()
    (record_dir / "data.txt").write_text("hi")
    executor = LocalExecutor()

    result = await executor.run(
        [sys.executable, "-c", f"print(open(r'{record_dir}/data.txt').read())"],
        tmp_path,
        timeout=5,
        output_cap=1024,
        policy=MountPolicy(readonly_paths=[str(record_dir)]),
    )

    assert result.exit_code == 0
    assert result.stdout.strip() == "hi"


async def test_staged_file_is_visible_to_the_command(tmp_path: Path) -> None:
    """A `stage` entry is readable at its workdir-relative path when the
    command runs."""
    executor = LocalExecutor()
    rel = stage_path(".txt")

    result = await executor.run(
        [sys.executable, "-c", f"print(open({str(tmp_path / rel)!r}).read())"],
        tmp_path,
        timeout=5,
        output_cap=1024,
        stage={rel: "staged content"},
    )

    assert result.exit_code == 0
    assert result.stdout.strip() == "staged content"


async def test_staged_files_leave_nothing_in_the_workdir_after_run(
    tmp_path: Path,
) -> None:
    """The local backing's real staged files (and the dirs created for
    them) are gone once the call ends."""
    executor = LocalExecutor()
    rel = stage_path(".py")

    await executor.run(
        [sys.executable, "-c", "pass"],
        tmp_path,
        timeout=5,
        output_cap=1024,
        stage={rel: "x = 1"},
    )

    assert list(tmp_path.rglob("*")) == []


async def test_staged_files_leave_nothing_in_the_workdir_after_stream(
    tmp_path: Path,
) -> None:
    executor = LocalExecutor()
    rel = stage_path(".json")

    stream = executor.stream(
        [sys.executable, "-c", "print('ok')"],
        tmp_path,
        timeout=5,
        output_cap=1024,
        stage={rel: "{}"},
    )
    lines: list[str] = []
    async with contextlib.aclosing(stream):
        async for item in stream:
            if isinstance(item, ExecResult):
                break
            lines.append(item)

    assert lines == ["ok"]
    assert list(tmp_path.rglob("*")) == []


async def test_staging_keeps_a_pre_existing_app_dir(tmp_path: Path) -> None:
    """Cleanup removes only what staging created. A real project's
    `.pypsa-app` dir (and its content) survives a staged call."""
    app_dir = tmp_path / ".pypsa-app"
    app_dir.mkdir()
    (app_dir / "project.json").write_text("{}")
    executor = LocalExecutor()
    rel = stage_path(".py")

    await executor.run(
        [sys.executable, "-c", "pass"],
        tmp_path,
        timeout=5,
        output_cap=1024,
        stage={rel: "x = 1"},
    )

    assert (app_dir / "project.json").read_text() == "{}"
    assert sorted(p.name for p in app_dir.iterdir()) == ["project.json"]


async def test_write_text_lands_content_creating_parents(tmp_path: Path) -> None:
    executor = LocalExecutor()

    await executor.write_text("results/notes/summary.md", "# hi\n", tmp_path)

    assert (tmp_path / "results" / "notes" / "summary.md").read_text() == "# hi\n"


def test_stage_path_is_a_fresh_name_under_the_app_dir() -> None:
    """Staged inputs live under `.pypsa-app`, the one guest-writable place
    the microVM mount table keeps off the host."""
    first = stage_path(".py")
    second = stage_path(".py")
    assert first.startswith(".pypsa-app/")
    assert first.endswith(".py")
    assert first != second


async def test_run_with_a_readonly_policy_raises_and_spawns_nothing(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "ran"

    with pytest.raises(WorkdirReadonlyError, match="A run is live"):
        await LocalExecutor().run(
            [sys.executable, "-c", f"open({str(marker)!r}, 'w')"],
            tmp_path,
            timeout=5,
            output_cap=1024,
            policy=MountPolicy(workdir_readonly=True),
        )

    assert not marker.exists()


async def test_stream_with_a_readonly_policy_raises_before_yielding(
    tmp_path: Path,
) -> None:
    gen = LocalExecutor().stream(
        [sys.executable, "-c", "print(1)"],
        tmp_path,
        timeout=5,
        output_cap=1024,
        policy=MountPolicy(workdir_readonly=True),
    )

    with pytest.raises(WorkdirReadonlyError):
        await anext(gen)


async def test_run_refuses_a_stage_path_outside_the_app_dir(tmp_path: Path) -> None:
    with pytest.raises(WriteRefusedError):
        await LocalExecutor().run(
            [sys.executable, "-c", "pass"],
            tmp_path,
            timeout=5,
            output_cap=1024,
            stage={"src/stage.py": "x"},
        )

    assert not (tmp_path / "src").exists()


async def test_write_text_under_readonly_refuses_workdir_and_allows_live_dirs(
    tmp_path: Path,
) -> None:
    executor = LocalExecutor()
    policy = MountPolicy(workdir_readonly=True)

    with pytest.raises(WriteRefusedError, match=r"notes\.md"):
        await executor.write_text("notes.md", "x", tmp_path, policy=policy)
    await executor.write_text(".snakemake/x", "ok", tmp_path, policy=policy)

    assert not (tmp_path / "notes.md").exists()
    assert (tmp_path / ".snakemake" / "x").read_text() == "ok"


async def test_write_text_refuses_git_and_app_dir_always(tmp_path: Path) -> None:
    executor = LocalExecutor()

    for rel in (".git/hooks/pre-commit", ".pypsa-app/state"):
        with pytest.raises(WriteRefusedError):
            await executor.write_text(rel, "x", tmp_path)
