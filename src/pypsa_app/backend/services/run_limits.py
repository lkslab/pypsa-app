"""The two Prefect global concurrency limits that meter run VMs.

Every `microvm` run holds one slot from each of two named limits for the
whole launch+monitor window (`tasks/run_flow.py`). `RUN_VM_SLOTS_LIMIT`
caps how many run VMs exist on the launcher's host at once, and
`run_vm_project_limit` caps one project's own share of that host. Both are
upserted (never appended to) so a settings change takes effect on the next
boot or run without hand-editing Prefect's own state, and both are held
`strict=True` so a limit that Prefect has no record of blocks the run
rather than letting it through uncounted.
"""

from __future__ import annotations

import asyncio
import uuid  # noqa: TC003 used at runtime by ensure_run_vm_limits_sync's signature
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from typing import TYPE_CHECKING

from prefect import get_client
from prefect.client.schemas.actions import (
    GlobalConcurrencyLimitCreate,
    GlobalConcurrencyLimitUpdate,
)
from prefect.concurrency.sync import concurrency
from prefect.exceptions import ObjectNotFound

if TYPE_CHECKING:
    from collections.abc import Iterator

    from prefect.client.orchestration import PrefectClient

__all__ = [
    "RUN_VM_SLOTS_LIMIT",
    "ensure_run_vm_limits",
    "ensure_run_vm_limits_sync",
    "hold_run_vm_slot",
    "run_vm_project_limit",
]

# The host-wide cap on concurrent run VMs, sized by `Settings.run_vm_slots`.
RUN_VM_SLOTS_LIMIT = "run-vm-slots"


def run_vm_project_limit(project_id: uuid.UUID) -> str:
    """The per-project cap's name, sized by `Settings.run_vm_per_project`."""
    return f"run-vm-project-{project_id}"


async def _upsert_limit(client: PrefectClient, name: str, limit: int) -> None:
    """Create `name` at `limit` if Prefect has never heard of it, else
    correct its limit in place when the configured value has moved."""
    try:
        existing = await client.read_global_concurrency_limit_by_name(name)
    except ObjectNotFound:
        await client.create_global_concurrency_limit(
            GlobalConcurrencyLimitCreate(name=name, limit=limit, active=True)
        )
        return
    if existing.limit != limit:
        await client.update_global_concurrency_limit(
            name, GlobalConcurrencyLimitUpdate(limit=limit)
        )


async def ensure_run_vm_limits(
    *,
    slots: int,
    per_project: int | None = None,
    project_id: uuid.UUID | None = None,
) -> None:
    """Upsert the host-wide limit, and the caller's per-project limit when given.

    The lifespan calls this with `per_project`/`project_id` unset. Only the
    host-wide limit needs to exist before the app serves. A run flow calls
    it (through the sync wrapper below) with both, ahead of a specific
    project's own hold, since a per-project limit only ever needs to exist
    once that project is about to launch a run VM.
    """
    async with get_client() as client:
        await _upsert_limit(client, RUN_VM_SLOTS_LIMIT, slots)
        if per_project is not None and project_id is not None:
            await _upsert_limit(client, run_vm_project_limit(project_id), per_project)


def ensure_run_vm_limits_sync(
    *,
    slots: int,
    per_project: int | None = None,
    project_id: uuid.UUID | None = None,
) -> None:
    """Bridge into `ensure_run_vm_limits` from the run flow's sync tasks.

    The flow engine runs `prepare`/`launch`/`monitor` on a plain worker
    thread with no event loop of its own, so `asyncio.run` is the common
    path. The thread fallback covers a caller that somehow already has one
    running, mirroring `run_control._cancel_prefect_run_blocking`.
    """
    coro = ensure_run_vm_limits(
        slots=slots, per_project=per_project, project_id=project_id
    )
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(coro)
        return
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run, coro).result()


@contextmanager
def hold_run_vm_slot(project_id: uuid.UUID) -> Iterator[None]:
    """Hold one slot on both limits for the run this wraps.

    `strict=True` is what keeps a limit Prefect has no record of (never
    upserted, or deleted out from under a running deployment) from silently
    letting every run through uncounted instead of raising.
    """
    with concurrency(
        [RUN_VM_SLOTS_LIMIT, run_vm_project_limit(project_id)], occupy=1, strict=True
    ):
        yield
