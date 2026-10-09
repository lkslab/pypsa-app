"""The one place a one-shot subprocess runs from in the backend.

`run_command` owns the policy every call site used to reimplement on its own:
timeout, environment overrides layered over the inherited environment, and one
error family. `spawn_service` starts the one long-running child (the local
agent) and hands it back. `run_git` layers git's fixed commit identity and
terminal-prompt suppression on top of it, for the read-only diff machinery and
the workflow clone alike.

`agent_contract/knowledge.py` and `src/runner` are a deliberate exception: each
owns its own runner at its own process boundary.
"""

from __future__ import annotations

import asyncio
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
# Forced off so a workdir's own `.git/` config never runs code on the host,
# mirrored by `_GIT_ENV` in runner/backend.py.
# The empty credential.helper resets the helper list, so a 401 fails with
# git's own message instead of hanging in a host helper.
_GIT_HARDENING = (
    ("core.fsmonitor", "false"),
    ("core.hooksPath", "/dev/null"),
    ("credential.helper", ""),
)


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

    Terminal prompts and credential helpers are always disabled, so a private
    url fails instead of hanging a background flow on a prompt or a helper,
    and fsmonitor and hooks are always off, whatever `env` says. Raises
    `GitError`.
    """
    full_env = {"GIT_TERMINAL_PROMPT": "0", **(env or {})}
    # Appended after the caller's own GIT_CONFIG_* entries, so those survive
    # and the hardening, coming last, wins.
    count = int(full_env.get("GIT_CONFIG_COUNT", "0"))
    for offset, (key, value) in enumerate(_GIT_HARDENING):
        full_env[f"GIT_CONFIG_KEY_{count + offset}"] = key
        full_env[f"GIT_CONFIG_VALUE_{count + offset}"] = value
    full_env["GIT_CONFIG_COUNT"] = str(count + len(_GIT_HARDENING))
    return run_command(
        ["git", *_GIT_IDENTITY, *args],
        cwd=cwd,
        timeout=timeout,
        env=full_env,
        check=check,
        error=GitError,
    )


async def spawn_service(
    argv: Sequence[str], *, env: Mapping[str, str]
) -> asyncio.subprocess.Process:
    """Start a long-running child and return it, the caller owning its lifetime.

    stdout and stderr are inherited, so the child logs into this process's
    streams. `env` overrides are layered over the inherited environment.
    """
    return await asyncio.create_subprocess_exec(
        *argv,
        env={**os.environ, **env},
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
    "spawn_service",
]
