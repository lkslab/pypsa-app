"""Resolve a PR head into a worktree via a bare clone under the data dir."""

from __future__ import annotations

import os
import shutil
import subprocess
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from testbench.config import BenchConfig

_HELPER = (
    '!f() { echo username=x-access-token; echo "password=$TESTBENCH_REPO_TOKEN"; }; f'
)


class PrTargetError(RuntimeError):
    """A git step failed; `stderr` carries git's output for the batch tail."""

    def __init__(self, message: str, stderr: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.stderr = stderr


def _bare(config: BenchConfig) -> Path:
    return config.data_dir / "pr" / "repo.git"


def _git(
    args: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None
) -> str:
    full_env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})}
    try:
        done = subprocess.run(  # noqa: S603
            ["git", *args],  # noqa: S607
            cwd=cwd,
            env=full_env,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        msg = f"git could not run: {exc}"
        raise PrTargetError(msg, str(exc)) from exc
    if done.returncode != 0:
        verb = "fetch" if "fetch" in args else args[0]
        msg = f"git {verb} failed"
        raise PrTargetError(msg, done.stderr.strip())
    return done.stdout.strip()


def fetch_head(config: BenchConfig, pr: int, ref: str) -> str:
    """Fetch `refs/pull/<pr>/head` into `ref` of the bare clone; return its sha."""
    if config.repo_url is None or config.repo_token is None:
        msg = "TESTBENCH_REPO_URL and TESTBENCH_REPO_TOKEN must be set"
        raise PrTargetError(msg)
    bare = _bare(config)
    if not (bare / "HEAD").exists():
        bare.mkdir(parents=True, exist_ok=True)
        _git(["init", "--bare", str(bare)])
    _git(
        [
            "-c",
            "credential.helper=",
            "-c",
            f"credential.helper={_HELPER}",
            "fetch",
            "--force",
            config.repo_url,
            f"+refs/pull/{pr}/head:{ref}",
        ],
        cwd=bare,
        env={"TESTBENCH_REPO_TOKEN": config.repo_token.get_secret_value()},
    )
    return _git(["rev-parse", ref], cwd=bare)


def add_worktree(config: BenchConfig, pr: int, sha: str) -> Path:
    """Check `sha` out detached under data_dir/pr/worktrees, replacing a leftover."""
    bare = _bare(config)
    path = config.data_dir / "pr" / "worktrees" / f"pr{pr}-{sha[:7]}"
    if path.exists():
        shutil.rmtree(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _git(["worktree", "prune"], cwd=bare)
    _git(["worktree", "add", "-f", "--detach", str(path), sha], cwd=bare)
    return path


def remove(config: BenchConfig, worktree: Path, ref: str) -> None:
    """Drop the worktree and the fetched ref; the bare clone stays."""
    bare = _bare(config)
    try:
        if worktree.exists():
            _git(["worktree", "remove", "--force", str(worktree)], cwd=bare)
    finally:
        shutil.rmtree(worktree, ignore_errors=True)
        _git(["worktree", "prune"], cwd=bare)
        _git(["update-ref", "-d", ref], cwd=bare)
