"""The backend's one subprocess boundary, contracted against real tiny
processes: `sh -c` for generic commands, real `git` for the git wrapper.
Nothing here is faked — a passing suite is a passing subprocess policy.
"""

from __future__ import annotations

import os
import time
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.process.command import (
    CommandError,
    CommandTimeoutError,
    GitError,
    run_command,
    run_git,
)
from pypsa_app.backend.process.supervise import heartbeat, supervise
from tests.helpers.git import git
from tests.helpers.waiting import wait_for

if TYPE_CHECKING:
    from pathlib import Path


def _wait_dead(pid: int, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


# --- run_command -------------------------------------------------------


def test_run_command_returns_output_for_a_passing_command(tmp_path: Path) -> None:
    result = run_command(
        ["sh", "-c", "echo out; echo err >&2"], cwd=tmp_path, timeout=5
    )

    assert result.stdout == "out\n"
    assert result.stderr == "err\n"
    assert result.returncode == 0
    assert result.ok is True


def test_run_command_returns_output_for_a_failing_command_with_check_false(
    tmp_path: Path,
) -> None:
    result = run_command(
        ["sh", "-c", "echo err >&2; exit 3"], cwd=tmp_path, timeout=5, check=False
    )

    assert result.stderr == "err\n"
    assert result.returncode == 3
    assert result.ok is False


def test_check_true_on_nonzero_raises_command_error_with_stripped_stderr(
    tmp_path: Path,
) -> None:
    with pytest.raises(CommandError) as excinfo:
        run_command(["sh", "-c", "echo boom >&2; exit 1"], cwd=tmp_path, timeout=5)

    assert excinfo.value.detail == "boom"


def test_missing_binary_raises_command_error_with_check_true(tmp_path: Path) -> None:
    with pytest.raises(CommandError):
        run_command(["no-such-binary-xyz"], cwd=tmp_path, timeout=5)


def test_missing_binary_returns_127_with_check_false(tmp_path: Path) -> None:
    result = run_command(["no-such-binary-xyz"], cwd=tmp_path, timeout=5, check=False)

    assert result.returncode == 127
    assert result.stdout == ""
    assert result.stderr != ""


def test_timeout_raises_command_timeout_error_and_kills_the_child(
    tmp_path: Path,
) -> None:
    pidfile = tmp_path / "pid"
    argv = ["sh", "-c", f"echo $$ > {pidfile}; sleep 5"]

    with pytest.raises(CommandTimeoutError):
        run_command(argv, cwd=tmp_path, timeout=0.3)

    pid = int(pidfile.read_text().strip())
    assert _wait_dead(pid), "the timed-out child outlived the call"


def test_env_overrides_are_layered_over_the_inherited_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PYPSA_APP_TEST_INHERITED", "from-parent")

    result = run_command(
        ["sh", "-c", "echo $PYPSA_APP_TEST_INHERITED $PYPSA_APP_TEST_OVERRIDE"],
        cwd=tmp_path,
        timeout=5,
        env={"PYPSA_APP_TEST_OVERRIDE": "from-override"},
    )

    assert result.stdout == "from-parent from-override\n"


# --- run_git -------------------------------------------------------------


def test_run_git_commits_with_the_fixed_identity(tmp_path: Path) -> None:
    git("init", "-b", "main", cwd=tmp_path)
    (tmp_path / "f.txt").write_text("x")
    run_git(["add", "f.txt"], cwd=tmp_path)

    run_git(["commit", "-m", "init"], cwd=tmp_path)

    email = run_git(["log", "-1", "--format=%ae"], cwd=tmp_path).stdout.strip()
    assert email == "pypsa-app@localhost"


def test_run_git_raises_git_error_on_a_bad_revision(tmp_path: Path) -> None:
    git("init", "-b", "main", cwd=tmp_path)

    with pytest.raises(GitError):
        run_git(["rev-parse", "no-such-committish"], cwd=tmp_path)


# --- supervise -------------------------------------------------------------


def test_supervise_delivers_lines_in_order_and_returns_the_exit_code(
    tmp_path: Path,
) -> None:
    lines: list[str] = []

    rc = supervise(
        ["sh", "-c", "echo one; echo two; exit 7"], cwd=tmp_path, on_line=lines.append
    )

    assert lines == ["one", "two"]
    assert rc == 7


def test_supervise_kills_the_process_group_when_on_line_raises(
    tmp_path: Path,
) -> None:
    pidfile = tmp_path / "grandchild.pid"
    argv = ["sh", "-c", f"sleep 30 & echo $! > {pidfile}; echo x; wait"]

    class BoomError(Exception):
        pass

    def on_line(line: str) -> None:
        raise BoomError(line)

    with pytest.raises(BoomError):
        supervise(argv, cwd=tmp_path, on_line=on_line)

    grandchild_pid = wait_for(
        lambda: int(pidfile.read_text().strip()) if pidfile.is_file() else None,
        timeout=5.0,
        message="grandchild pidfile was never written",
    )
    assert _wait_dead(grandchild_pid), "the workflow's grandchild outlived supervise"


# --- heartbeat -------------------------------------------------------------


def test_heartbeat_calls_beat_immediately_and_stops_after_the_context_exits() -> None:
    calls: list[int] = []

    with heartbeat(lambda: calls.append(1), interval=5.0):
        wait_for(
            lambda: True if calls else None,
            timeout=2.0,
            message="heartbeat never called beat immediately",
        )
        # Well inside the 5s interval: only the immediate call has landed.
        assert calls == [1]

    settled = len(calls)
    time.sleep(0.2)
    assert len(calls) == settled, "heartbeat kept calling beat after the context exited"
