"""The Prefect global concurrency limits that queue runs.

Every run holds its project's `project_run_limit` (size 1) for the whole
launch+monitor window (`tasks/run_flow.py`), since a project's workdir is one
git checkout and the launcher refuses a second live run in it. A same-project
run therefore waits QUEUED on the limit instead of failing the launcher's busy
check. A `microvm` run also holds one slot of `RUN_VM_SLOTS_LIMIT`, capping
how many run VMs exist on the launcher's host at once. Limits are upserted
(never appended to) so a settings change takes effect on the next boot or run
without hand-editing Prefect's own state, and held `strict=True` so a limit
Prefect has no record of blocks the run rather than letting it through
uncounted.
"""

from __future__ import annotations

import asyncio
import uuid  # noqa: TC003 used at runtime by ensure_run_limits_sync's signature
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
    "ensure_run_limits",
    "ensure_run_limits_sync",
    "hold_run_slots",
    "project_run_limit",
]

# The host-wide cap on concurrent run VMs, sized by `Settings.run_vm_slots`.
RUN_VM_SLOTS_LIMIT = "run-vm-slots"

# How long a killed flow's slots stay taken before Prefect reclaims them.
_LEASE_SECONDS = 60


def project_run_limit(project_id: uuid.UUID) -> str:
    """The per-project run lock's name, always sized 1."""
    return f"project-run-{project_id}"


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


async def ensure_run_limits(
    *,
    slots: int | None = None,
    project_id: uuid.UUID | None = None,
) -> None:
    """Upsert the host-wide VM limit and/or one project's run lock.

    The lifespan passes only `slots`. A run flow passes its `project_id`,
    plus `slots` when it is about to hold a run VM.
    """
    async with get_client() as client:
        if slots is not None:
            await _upsert_limit(client, RUN_VM_SLOTS_LIMIT, slots)
        if project_id is not None:
            await _upsert_limit(client, project_run_limit(project_id), 1)


def ensure_run_limits_sync(
    *,
    slots: int | None = None,
    project_id: uuid.UUID | None = None,
) -> None:
    """Bridge into `ensure_run_limits` from the run flow's sync tasks.

    The flow engine runs `prepare`/`launch`/`monitor` on a plain worker
    thread with no event loop of its own, so `asyncio.run` is the common
    path. The thread fallback covers a caller that somehow already has one
    running, mirroring `control._cancel_prefect_run_blocking`.
    """
    coro = ensure_run_limits(slots=slots, project_id=project_id)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(coro)
        return
    with ThreadPoolExecutor(max_workers=1) as pool:
        pool.submit(asyncio.run, coro).result()


@contextmanager
def hold_run_slots(project_id: uuid.UUID, *, vm: bool) -> Iterator[None]:
    """Hold the project's run lock, plus a run VM slot when `vm`.

    Both are acquired in one all-or-nothing call, so a run waiting on its
    project never sits on a host VM slot. The lease is renewed in the
    background, so its duration only bounds how long a killed flow's slots
    stay taken. A renewal failure is logged, not raised, so a Prefect API blip
    never kills a long run. The launcher's busy check still guards the workdir
    if the lease lapses.
    """
    names = [project_run_limit(project_id)]
    if vm:
        names.append(RUN_VM_SLOTS_LIMIT)
    with concurrency(
        names,
        occupy=1,
        strict=True,
        lease_duration=_LEASE_SECONDS,
        raise_on_lease_renewal_failure=False,
    ):
        yield
