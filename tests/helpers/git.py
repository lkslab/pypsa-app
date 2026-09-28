"""Run a real git command with a throwaway test identity."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path


def git(*args: str, cwd: Path) -> str:
    """Run ``git *args`` in ``cwd`` under a fixed test identity, return stdout."""
    result = subprocess.run(
        ["git", "-c", "user.email=test@test", "-c", "user.name=test", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    )
    return result.stdout.strip()


def mark_checkout(path: Path) -> None:
    """Leave what a clone leaves, as far as `is_checkout` cares: `.git/HEAD`."""
    (path / ".git").mkdir(parents=True, exist_ok=True)
    (path / ".git" / "HEAD").touch()
