"""The Prefect global concurrency limits that queue runs.

Every run holds its project's `project_run_limit` (size 1) for the whole
launch, monitor and pull window (`tasks/run_flow.py`), since a project's workdir is one
git checkout and runner refuses a second live run in it. A same-project
run therefore waits QUEUED on the limit instead of failing runner's busy
check. A `microvm` run also holds one slot of `RUN_VM_SLOTS_LIMIT`, capping
how many run VMs exist on runner's host at once. Limits are upserted
(never appended to) so a settings change takes effect on the next boot or run
without hand-editing Prefect's own state, and held `strict=True` so a limit
Prefect has no record of blocks the run rather than letting it through
uncounted.

Slots are held through explicit lease primitives rather than Prefect's own
`concurrency()` context manager, which never exposes the lease id it
acquires: `acquire_run_slots` blocks (retrying past its own per-attempt wait)
until a lease is granted and hands back its id, `hold_lease` renews that
lease in the background for the span of a `with` block and releases it on
exit, and `renew_lease`/`release_lease` let a caller drive a lease it
acquired earlier by id alone. That split is what lets the run flow's own
supervisor (`tasks/run_flow.py`'s `_held_slots`) persist the lease id on the
run row: the reconciler that later adopts a dead flow's run can renew the
same lease instead of re-acquiring it, so an adopted run keeps the slots its
dead flow held.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid  # noqa: TC003 used at runtime by ensure_run_limits_sync's signature
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from typing import TYPE_CHECKING

import httpx
from prefect import get_client
from prefect.client.schemas.actions import (
    GlobalConcurrencyLimitCreate,
    GlobalConcurrencyLimitUpdate,
)
from prefect.concurrency._leases import maintain_concurrency_lease
from prefect.concurrency._sync import (  # the one private import besides _leases
    acquire_concurrency_slots_with_lease,
    release_concurrency_slots_with_lease,
)
from prefect.concurrency.asyncio import ConcurrencySlotAcquisitionError
from prefect.exceptions import (
    ObjectAlreadyExists,
    ObjectNotFound,
    PrefectHTTPStatusError,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from prefect.client.orchestration import PrefectClient

__all__ = [
    "ACQUIRE_ATTEMPT_SECONDS",
    "LEASE_SECONDS",
    "RUN_VM_SLOTS_LIMIT",
    "acquire_run_slots",
    "ensure_run_limits",
    "ensure_run_limits_sync",
    "hold_lease",
    "project_run_limit",
    "release_lease",
    "renew_lease",
]

logger = logging.getLogger(__name__)

# The host-wide cap on concurrent run VMs, sized by `Settings.run_vm_slots`.
RUN_VM_SLOTS_LIMIT = "run-vm-slots"

# How long a lease stays valid without a renewal before Prefect reclaims its
# slots. Must stay above the reconciler's own idea of "dead": `_HEARTBEAT_STALE`
# (120s, services/runs/reconcile.py) plus one `run_sync_interval` tick (10s
# default) for the reconciler to notice and renew a dead flow's lease before it
# lapses, so a run that is merely slow to heartbeat never loses its slots out
# from under it.
LEASE_SECONDS = 180

# How long `acquire_run_slots` sleeps between a "still full" answer and its
# next attempt. Bounds how long a wait can go unreported through `on_wait`,
# not how long the caller waits overall.
ACQUIRE_ATTEMPT_SECONDS = 30

# The status Prefect's concurrency-lease renew endpoint answers with once a
# lease has expired or was already released, the only "this lease is gone"
# case it defines. A 404 would mean something else entirely (a routing or
# config problem) and should propagate rather than read as "safe to adopt".
_LEASE_RENEW_GONE_STATUS = 410


def project_run_limit(project_id: uuid.UUID) -> str:
    """The per-project run lock's name, always sized 1."""
    return f"project-run-{project_id}"


async def _upsert_limit(client: PrefectClient, name: str, limit: int) -> None:
    """Create `name` at `limit` if Prefect has never heard of it, else
    correct its limit in place when the configured value has moved.

    The read-then-create is not atomic, so two callers can both read
    `ObjectNotFound` and both try to create: the loser's create raises
    `ObjectAlreadyExists` (409), which is swallowed here rather than
    propagated, since every creator for a given `name` always passes the
    same `limit` — the winner's create already left the limit this call
    would have set.
    """
    try:
        existing = await client.read_global_concurrency_limit_by_name(name)
    except ObjectNotFound:
        with suppress(ObjectAlreadyExists):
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


def _still_locked(exc: ConcurrencySlotAcquisitionError) -> bool:
    """Whether `exc` wraps the 423 Prefect answers while every slot is held.

    `ConcurrencySlotAcquisitionError` also covers a `strict` limit that does
    not exist (raised bare, no `__cause__`). This is the only way to tell
    "still full, keep waiting" apart from "will never succeed, stop
    retrying".
    """
    cause = exc.__cause__
    return (
        isinstance(cause, httpx.HTTPStatusError)
        and cause.response.status_code == httpx.codes.LOCKED
    )


def acquire_run_slots(
    project_id: uuid.UUID, *, vm: bool, on_wait: Callable[[], None]
) -> uuid.UUID:
    """Block until the project lock, plus a run VM slot when `vm`, are held.

    Every attempt requests all names in one all-or-nothing call, so a caller
    blocked behind another holder of the same project lock never sits on a
    run VM slot meanwhile. Each attempt is a single non-blocking request
    (`max_retries=0`, no `timeout_seconds`) rather than Prefect's own
    blocking retry: a per-attempt `timeout_seconds` wraps Prefect's *whole*
    retry loop in a cancellation scope, and that scope can fire after the
    server has already granted the lease but before the response reaches
    this call, so nobody ever learns its id and it sits held for
    `LEASE_SECONDS` on nothing. A 423 (still full) response never grants a
    lease, so there is nothing to leak; `on_wait` is the caller's own
    liveness signal (e.g. a QUEUED heartbeat), fired on every retry. A
    missing limit under `strict` propagates as
    `ConcurrencySlotAcquisitionError` rather than retrying, since no amount
    of waiting fixes that.
    """
    names = [project_run_limit(project_id)]
    if vm:
        names.append(RUN_VM_SLOTS_LIMIT)
    while True:
        try:
            response = acquire_concurrency_slots_with_lease(
                names,
                1,
                lease_duration=LEASE_SECONDS,
                strict=True,
                max_retries=0,
            )
        except ConcurrencySlotAcquisitionError as exc:
            if not _still_locked(exc):
                raise
            on_wait()
            time.sleep(ACQUIRE_ATTEMPT_SECONDS)
            continue
        return response.lease_id


@contextmanager
def hold_lease(lease_id: uuid.UUID) -> Iterator[None]:
    """Renew `lease_id` in the background for the span of the `with` block.

    Wraps `maintain_concurrency_lease` with
    `raise_on_lease_renewal_failure=False`, so a transient Prefect API blip
    never kills a long run; runner's own busy check still guards the workdir
    if the lease actually lapses. Always releases the lease on exit, success
    or not.
    """
    try:
        with maintain_concurrency_lease(
            lease_id, LEASE_SECONDS, raise_on_lease_renewal_failure=False
        ):
            yield
    finally:
        release_lease(lease_id)


def renew_lease(lease_id: uuid.UUID) -> bool:
    """Renew `lease_id` for another `LEASE_SECONDS`.

    Returns `False` when Prefect no longer knows the lease (expired or
    already released) instead of raising, so a caller like the reconciler can
    treat that as "safe to adopt" without a broad except of its own. Any
    other error propagates, the caller decides whether that is fatal.
    """
    with get_client(sync_client=True) as client:
        try:
            client.renew_concurrency_lease(
                lease_id=lease_id, lease_duration=LEASE_SECONDS
            )
        except PrefectHTTPStatusError as exc:
            if exc.response.status_code == _LEASE_RENEW_GONE_STATUS:
                return False
            raise
    return True


def release_lease(lease_id: uuid.UUID) -> None:
    """Best-effort, idempotent release of `lease_id`.

    Safe to call more than once and safe to call on a lease Prefect has
    already reclaimed: the decrement-with-lease endpoint answers 204 and does
    nothing when it finds no such lease, so that case never raises here at
    all. A genuine failure is logged rather than raised, since the caller is
    always in a cleanup path (`hold_lease`'s `finally`, or the reconciler
    proving a job gone) where releasing is a courtesy, not something the
    run's own outcome should hinge on.
    """
    try:
        release_concurrency_slots_with_lease(lease_id)
    except Exception:
        logger.warning(
            "Failed to release lease %s",
            lease_id,
            exc_info=True,
            extra={"lease_id": str(lease_id)},
        )
