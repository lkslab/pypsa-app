"""The per-host table of workdir locks."""

import asyncio
from pathlib import Path


class WorkdirLocks:
    """One call per project directory per host, beside the VM cap.

    The microVM executor takes it before a VM slot.
    """

    def __init__(self) -> None:
        self._locks: dict[Path, asyncio.Lock] = {}

    def lock(self, cwd: Path) -> asyncio.Lock:
        """The lock for `cwd` as given; callers pass the resolved path."""
        return self._locks.setdefault(cwd, asyncio.Lock())
