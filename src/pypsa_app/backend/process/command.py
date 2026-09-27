"""The one place a one-shot subprocess runs from in the backend.

`run_command` owns the policy every call site used to reimplement on its own:
timeout, environment overrides layered over the inherited environment, and one
error family. `run_git` layers git's fixed commit identity and terminal-prompt
suppression on top of it, for the read-only diff machinery and the workflow
clone alike.

`agent/knowledge.py` and `src/runner` are a deliberate exception: each
owns its own runner at its own process boundary.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pypsa_app.backend.errors import DomainError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from pathlib import Path

# A generic command's ceiling and a clone's much longer one (network fetch).
GIT_TIMEOUT = 120.0
CLONE_TIMEOUT = 1800.0

# The identity a handful of git commands insist on, harmless for the rest.
_GIT_IDENTITY = ("-c", "user.email=pypsa-app@localhost", "-c", "user.name=pypsa-app")
# The two settings that execute code on read-only git calls (`status`, `diff`),
# forced off so config planted in a workdir's `.git/` never runs on the host.
# runner/backend.py carries a copy for its launch probes.
_GIT_HARDENING_ENV = {
    "GIT_CONFIG_COUNT": "2",
    "GIT_CONFIG_KEY_0": "core.fsmonitor",
    "GIT_CONFIG_VALUE_0": "false",
    "GIT_CONFIG_KEY_1": "core.hooksPath",
    "GIT_CONFIG_VALUE_1": "/dev/null",
}


class CommandError(DomainError):
    """A subprocess failed. The message carries its stderr."""

    status_code = 422


class CommandTimeoutError(CommandError):
    """A subprocess exceeded its timeout and was killed."""


class GitError(CommandError):
    """A git invocation failed. The message carries git's stderr."""


@dataclass(frozen=True)
class CommandResult:
    """A finished subprocess: its argv, exit code, and captured output."""

    argv: tuple[str, ...]
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


def run_command(
    argv: Sequence[str],
    *,
    cwd: Path,
    timeout: float,
    env: Mapping[str, str] | None = None,
    check: bool = True,
    error: type[CommandError] = CommandError,
) -> CommandResult:
    """Run `argv` in `cwd`, capturing its output.

    `env` overrides are layered over the inherited environment; callers pass
    overrides, never a full environment. Non-zero exit with `check=True`
    raises `error`, its message the stripped stderr (or a generic one when
    stderr is empty). A missing binary or unreadable `cwd` raises `error` too
    when `check`, else comes back as a `returncode=127` result. A timeout
    always raises `CommandTimeoutError`, `check` or not.
    """
    full_env = {**os.environ, **env} if env else None
    try:
        result = subprocess.run(  # noqa: S603
            argv,
            cwd=cwd,
            env=full_env,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        msg = f"{argv[0]} timed out after {timeout:g}s"
        raise CommandTimeoutError(msg) from exc
    except OSError as exc:
        if check:
            raise error(str(exc)) from exc
        return CommandResult(
            argv=tuple(argv), returncode=127, stdout="", stderr=str(exc)
        )
    if check and result.returncode != 0:
        message = (
            result.stderr.strip() or f"{argv[0]} failed (exit {result.returncode})"
        )
        raise error(message)
    return CommandResult(
        argv=tuple(argv),
        returncode=result.returncode,
        stdout=result.stdout,
        stderr=result.stderr,
    )


def run_git(
    args: Sequence[str],
    *,
    cwd: Path,
    timeout: float = GIT_TIMEOUT,
    env: Mapping[str, str] | None = None,
    check: bool = True,
) -> CommandResult:
    """Run a git command in `cwd` under the app's fixed commit identity.

    Terminal prompts are always disabled, so a private url fails instead of
    hanging a background flow on a credential prompt, and fsmonitor and hooks
    are always off, whatever `env` says. Raises `GitError`.
    """
    full_env = {"GIT_TERMINAL_PROMPT": "0", **(env or {}), **_GIT_HARDENING_ENV}
    return run_command(
        ["git", *_GIT_IDENTITY, *args],
        cwd=cwd,
        timeout=timeout,
        env=full_env,
        check=check,
        error=GitError,
    )


__all__ = [
    "CLONE_TIMEOUT",
    "GIT_TIMEOUT",
    "CommandError",
    "CommandResult",
    "CommandTimeoutError",
    "GitError",
    "run_command",
    "run_git",
]
