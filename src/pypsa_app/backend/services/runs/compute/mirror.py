"""`Mirror` is how a backend's workdir reaches the hub after a run.

`HubMirror` is the identity: a local run executes on the hub's own filesystem,
so there is nothing to pull and every path already lies under the hub workdir.
A backend that executes elsewhere brings its own mirror.
"""

from __future__ import annotations

import asyncio
import os
import posixpath
from pathlib import Path
from typing import TYPE_CHECKING

from pypsa_app.backend.services.runs.compute import (
    CollectResult,
    ProposalState,
    contained_path,
    require_valid_workdir,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from runner.contentstore import Store
    from runner.mirrorfiles import FetchOutcome, FetchRequest, MirrorEntry

__all__ = ["HubMirror"]


def _read_tail(resolved: str, limit: int) -> str | None:
    try:
        with Path(resolved).open("rb") as handle:
            size = handle.seek(0, os.SEEK_END)
            handle.seek(max(0, size - limit))
            raw = handle.read(limit)
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        return None
    return raw.decode("utf-8", errors="replace")


class HubMirror:
    """The execution root is the hub workdir itself."""

    async def collect(
        self,
        job_id: str,  # noqa: ARG002 matches Mirror interface
        workdir: str,  # noqa: ARG002 matches Mirror interface
        pull: list[str] | None,  # noqa: ARG002 matches Mirror interface
    ) -> CollectResult:
        """A local run already executes at the hub, nothing to pull."""
        return CollectResult()

    async def deliver_proposal(
        self,
        job_id: str,  # noqa: ARG002 matches Mirror interface
        workdir: str,  # noqa: ARG002 matches Mirror interface
    ) -> ProposalState:
        """A hub run proposes nothing from a cluster."""
        return "none"

    @property
    def shares_storage(self) -> bool:
        return True

    async def index(
        self,
        workdir: str,  # noqa: ARG002 matches Mirror interface
        *,
        hash_budget: float,  # noqa: ARG002 matches Mirror interface
    ) -> list[MirrorEntry]:
        """The hub's tree is the workdir, there is no mirror to list."""
        return []

    async def fetch(
        self,
        workdir: str,  # noqa: ARG002 matches Mirror interface
        requests: list[FetchRequest],  # noqa: ARG002 matches Mirror interface
        store: Store,  # noqa: ARG002 matches Mirror interface
        *,
        on_progress: Callable[[int], None] | None = None,  # noqa: ARG002 matches Mirror interface
        discard_mismatch: bool = False,  # noqa: ARG002 matches Mirror interface
    ) -> list[FetchOutcome]:
        """Every file is already on the hub, nothing to fetch."""
        return []

    async def workdir_relative(self, workdir: str, path: str) -> str | None:
        require_valid_workdir(workdir)
        resolved = contained_path(workdir, path)
        if resolved is None:
            return None
        return posixpath.relpath(resolved, posixpath.normpath(workdir))

    async def read_workdir_tail(
        self, workdir: str, path: str, limit: int
    ) -> str | None:
        require_valid_workdir(workdir)
        resolved = contained_path(workdir, path)
        if resolved is None:
            return None
        return await asyncio.to_thread(_read_tail, resolved, limit)
