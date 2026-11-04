"""The backend's one subprocess boundary, contracted against real tiny
processes: `sh -c` for generic commands, real `git` for the git wrapper.
Nothing here is faked — a passing suite is a passing subprocess policy.
"""

from __future__ import annotations

import os
import time
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import UnavailableError, UnprocessableError
from pypsa_app.backend.process.command import run_command, run_git
from tests.helpers.git import git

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


def test_check_true_on_nonzero_raises_unprocessable_with_stripped_stderr(
    tmp_path: Path,
) -> None:
    with pytest.raises(UnprocessableError) as excinfo:
        run_command(["sh", "-c", "echo boom >&2; exit 1"], cwd=tmp_path, timeout=5)

    assert excinfo.value.detail == "boom"


def test_missing_binary_raises_unprocessable_with_check_true(tmp_path: Path) -> None:
    with pytest.raises(UnprocessableError):
        run_command(["no-such-binary-xyz"], cwd=tmp_path, timeout=5)


def test_missing_binary_returns_127_with_check_false(tmp_path: Path) -> None:
    result = run_command(["no-such-binary-xyz"], cwd=tmp_path, timeout=5, check=False)

    assert result.returncode == 127
    assert result.stdout == ""
    assert result.stderr != ""


def test_timeout_raises_unavailable_and_kills_the_child(
    tmp_path: Path,
) -> None:
    pidfile = tmp_path / "pid"
    argv = ["sh", "-c", f"echo $$ > {pidfile}; sleep 5"]

    with pytest.raises(UnavailableError):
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


def test_run_git_disables_credential_helpers(tmp_path: Path) -> None:
    """A 401 from a remote must fail at once with git's own message, never
    hang in a host credential helper (gh's hangs for minutes without a
    keyring)."""
    hanging = tmp_path / "hang.sh"
    hanging.write_text("#!/bin/sh\nsleep 30\n")
    hanging.chmod(0o755)
    env = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "credential.helper",
        "GIT_CONFIG_VALUE_0": f"!{hanging}",
    }
    started = time.monotonic()
    result = run_git(
        ["config", "--get-all", "credential.helper"],
        cwd=tmp_path,
        env=env,
        check=False,
    )
    assert result.stdout.splitlines()[-1] == ""
    # The helper list resets after the caller's entry, so the hang never runs.
    helpers = run_git(["credential", "fill"], cwd=tmp_path, env=env, check=False)
    assert time.monotonic() - started < 5
    assert not helpers.ok


def test_run_git_raises_git_error_on_a_bad_revision(tmp_path: Path) -> None:
    git("init", "-b", "main", cwd=tmp_path)

    with pytest.raises(UnprocessableError):
        run_git(["rev-parse", "no-such-committish"], cwd=tmp_path)
