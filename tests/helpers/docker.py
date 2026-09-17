"""Run a real `docker` command against the compose stack's containers."""

from __future__ import annotations

import subprocess


def docker(*args: str, timeout: float = 120.0) -> str:
    """Run ``docker *args``, return stdout stripped."""
    result = subprocess.run(
        ["docker", *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return result.stdout.strip()
