"""Tests for the two Prefect global concurrency limits gating run VMs.

`ensure_run_vm_limits`/`hold_run_vm_slot` are exercised directly against the
session's real Prefect API harness first, then through the run flow itself
(`FakeComputeBackend` reporting the `microvm` runtime) to prove the flow
actually holds a slot around launch+monitor rather than just calling into a
mocked seam.
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from contextlib import contextmanager
from typing import TYPE_CHECKING
from unittest.mock import Mock

import pytest
from prefect import get_client
from prefect.concurrency.asyncio import ConcurrencySlotAcquisitionError
from prefect.exceptions import ObjectNotFound
from pydantic import ValidationError
from sqlalchemy import select

from pypsa_app.backend.models import (
    Project,
    Run,
    RunStatus,
    SnakedispatchBackend,
    User,
)
from pypsa_app.backend.services.project_workdir import project_dir
from pypsa_app.backend.services.run_limits import (
    RUN_VM_SLOTS_LIMIT,
    ensure_run_vm_limits,
    hold_run_vm_slot,
    run_vm_user_limit,
)
from pypsa_app.backend.settings import SERVER_ONLY_FIELDS, Settings
from pypsa_app.backend.tasks import run_flow
from snakedispatch.models import HealthResponse, JobStatusResponse
from tests.helpers.compute import FakeComputeBackend, install_fake_backend
from tests.helpers.flows import new_flow_run
from tests.helpers.users import add_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.prefect

WORKFLOW_URL = "https://example.invalid/workflow.git"

MICROVM_HEALTH = HealthResponse(status="ok", transport=True, runtime="microvm")
UNSAFE_PROCESS_HEALTH = HealthResponse(
    status="ok", transport=True, runtime="unsafe-process"
)

# A single terminal entry: FakeComputeBackend holds on the last entry once
# exhausted, so every call (create, and every monitor status tick) returns
# this immediately, ending the flow in one tick with no artificial delay.
IMMEDIATE_EXIT = [JobStatusResponse(job_id="x", state="exited", exit_code=0)]


# --- run_limits, direct against the Prefect harness --------------------------


async def _read_limit(name: str):
    async with get_client() as client:
        return await client.read_global_concurrency_limit_by_name(name)


async def _delete_limit(name: str) -> None:
    async with get_client() as client:
        try:
            await client.delete_global_concurrency_limit_by_name(name)
        except ObjectNotFound:
            pass


async def test_ensure_run_vm_limits_creates_both_limits_and_is_idempotent() -> None:
    user_id = uuid.uuid4()

    await ensure_run_vm_limits(slots=2, per_user=3, user_id=user_id)

    slots_limit = await _read_limit(RUN_VM_SLOTS_LIMIT)
    user_limit = await _read_limit(run_vm_user_limit(user_id))
    assert slots_limit.limit == 2
    assert slots_limit.active is True
    assert user_limit.limit == 3

    # Calling again with the same values is a no-op, not a second limit.
    await ensure_run_vm_limits(slots=2, per_user=3, user_id=user_id)
    assert (await _read_limit(RUN_VM_SLOTS_LIMIT)).limit == 2


async def test_ensure_run_vm_limits_lowers_an_existing_limit() -> None:
    user_id = uuid.uuid4()
    await ensure_run_vm_limits(slots=2, per_user=2, user_id=user_id)

    await ensure_run_vm_limits(slots=1, per_user=1, user_id=user_id)

    assert (await _read_limit(RUN_VM_SLOTS_LIMIT)).limit == 1
    assert (await _read_limit(run_vm_user_limit(user_id))).limit == 1


async def test_ensure_run_vm_limits_without_a_user_only_touches_the_shared_limit() -> (
    None
):
    """The lifespan's own call shape: no per-user limit to size yet."""
    await ensure_run_vm_limits(slots=4)

    assert (await _read_limit(RUN_VM_SLOTS_LIMIT)).limit == 4


def test_hold_run_vm_slot_blocks_a_second_holder_until_the_first_releases() -> None:
    user_a, user_b = uuid.uuid4(), uuid.uuid4()

    asyncio.run(ensure_run_vm_limits(slots=1, per_user=5, user_id=user_a))
    asyncio.run(ensure_run_vm_limits(slots=1, per_user=5, user_id=user_b))

    first_acquired = threading.Event()
    release_first = threading.Event()
    second_acquired = threading.Event()

    def _hold_first() -> None:
        with hold_run_vm_slot(user_a):
            first_acquired.set()
            release_first.wait(timeout=10)

    def _hold_second() -> None:
        with hold_run_vm_slot(user_b):
            second_acquired.set()

    t1 = threading.Thread(target=_hold_first)
    t2 = threading.Thread(target=_hold_second)
    t1.start()
    assert first_acquired.wait(timeout=10)
    t2.start()

    # The shared "run-vm-slots" limit is at 1, so the second holder must
    # still be blocked behind the first, even though it has its own
    # per-user limit with headroom to spare.
    time.sleep(0.2)
    assert not second_acquired.is_set()

    release_first.set()
    t1.join(timeout=10)
    assert second_acquired.wait(timeout=10)
    t2.join(timeout=10)


def test_hold_run_vm_slot_two_holders_overlap_when_capacity_allows_it() -> None:
    """The counterpart to the blocking test above: two users, each with
    their own per-user headroom, both hold the shared limit at once once its
    capacity allows it (2), rather than queuing behind one another."""
    user_a, user_b = uuid.uuid4(), uuid.uuid4()
    asyncio.run(ensure_run_vm_limits(slots=2, per_user=5, user_id=user_a))
    asyncio.run(ensure_run_vm_limits(slots=2, per_user=5, user_id=user_b))

    both_acquired = threading.Event()
    acquired = set()
    release = threading.Event()
    lock = threading.Lock()

    def _hold(user_id: uuid.UUID, key: str) -> None:
        with hold_run_vm_slot(user_id):
            with lock:
                acquired.add(key)
                if len(acquired) == 2:
                    both_acquired.set()
            release.wait(timeout=10)

    t1 = threading.Thread(target=_hold, args=(user_a, "a"))
    t2 = threading.Thread(target=_hold, args=(user_b, "b"))
    t1.start()
    t2.start()

    assert both_acquired.wait(timeout=10)
    release.set()
    t1.join(timeout=10)
    t2.join(timeout=10)


def test_hold_run_vm_slot_raises_when_the_slots_limit_is_missing() -> None:
    user_id = uuid.uuid4()
    asyncio.run(_delete_limit(RUN_VM_SLOTS_LIMIT))
    asyncio.run(_delete_limit(run_vm_user_limit(user_id)))

    with pytest.raises(ConcurrencySlotAcquisitionError), hold_run_vm_slot(user_id):
        pytest.fail("should never enter the block")


# --- settings ------------------------------------------------------------


def test_run_vm_slots_and_per_user_are_server_only() -> None:
    assert {"run_vm_slots", "run_vm_per_user"} <= SERVER_ONLY_FIELDS


def test_run_vm_slots_and_per_user_reject_zero() -> None:
    with pytest.raises(ValidationError):
        Settings(run_vm_slots=0)
    with pytest.raises(ValidationError):
        Settings(run_vm_per_user=0)


# --- the run flow's own use of the slot ---------------------------------


@pytest.fixture
def app(app_factory):
    """A migrated database plus the admin user; no HTTP router needed."""
    return app_factory()


def _project(db: Session) -> Project:
    user = db.scalar(select(User).where(User.username == "system"))
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}", user_id=user.id)
    db.add(project)
    db.commit()
    return project


def _make_clone_dir(project: Project) -> None:
    (project_dir(project) / ".git").mkdir(parents=True, exist_ok=True)


def _backend(db: Session) -> SnakedispatchBackend:
    suffix = uuid.uuid4().hex[:6]
    backend = SnakedispatchBackend(
        name=f"b-{suffix}",
        url=f"http://backend-{suffix}.invalid",
        is_active=True,
    )
    db.add(backend)
    db.commit()
    return backend


def _queued_run(
    db: Session, project: Project, backend: SnakedispatchBackend, user: User
) -> Run:
    flow_run = new_flow_run(run_flow.run_workflow_flow)
    run = Run(
        id=flow_run.id,
        user_id=user.id,
        project_id=project.id,
        backend_id=backend.id,
        workflow=WORKFLOW_URL,
        status=RunStatus.QUEUED,
    )
    db.add(run)
    db.commit()
    run.flow_run = flow_run
    return run


def _execute(run: Run) -> None:
    from prefect.flow_engine import run_flow as _run_flow

    _run_flow(run_flow.run_workflow_flow, flow_run=run.flow_run)


def test_flow_holds_the_configured_slot_for_the_runs_owner_on_microvm(
    app, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_launch_and_monitor` wires the flow to the real `run_limits` seam:
    `ensure_run_vm_limits_sync` upserts with the run's own settings, and
    `hold_run_vm_slot` wraps launch+monitor for the run's owner.

    Actual cross-run serialization/overlap is proven directly against
    `hold_run_vm_slot` above (`test_hold_run_vm_slot_blocks_a_second_holder_
    until_the_first_releases` / `..._overlap_when_capacity_allows_it`): two
    *real* Prefect flow runs executed concurrently in one process (as these
    tests would need to, via `prefect.flow_engine.run_flow` on two threads)
    serialize on Prefect's own shared sync-to-async bridge the moment either
    flow body itself blocks inside a `with hold_run_vm_slot(...)` span,
    regardless of the concurrency limit's actual capacity — confirmed by
    reproducing it with a bare `@flow` calling only `hold_run_vm_slot` and
    `time.sleep`, no `run_limits`/`run_flow` code involved. That is a
    property of running two flows in one test process, never of production
    (each flow run there is its own worker-managed execution), so it is not
    something a wall-clock proof at this level could reliably show.
    """
    monkeypatch.setattr(run_flow.settings, "run_vm_slots", 3)
    monkeypatch.setattr(run_flow.settings, "run_vm_per_user", 2)
    ensure_calls: list[dict[str, object]] = []
    real_ensure = run_flow.ensure_run_vm_limits_sync

    def _spy_ensure(**kwargs: object) -> None:
        ensure_calls.append(kwargs)
        real_ensure(**kwargs)

    hold_calls: list[uuid.UUID] = []
    real_hold = run_flow.hold_run_vm_slot

    @contextmanager
    def _spy_hold(user_id: uuid.UUID):
        hold_calls.append(user_id)
        with real_hold(user_id):
            yield

    monkeypatch.setattr(run_flow, "ensure_run_vm_limits_sync", _spy_ensure)
    monkeypatch.setattr(run_flow, "hold_run_vm_slot", _spy_hold)

    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    user = add_user(db)
    fake = FakeComputeBackend(statuses=IMMEDIATE_EXIT, health_response=MICROVM_HEALTH)
    install_fake_backend(monkeypatch, fake)
    run = _queued_run(db, project, backend_row, user)

    _execute(run)

    assert ensure_calls == [{"slots": 3, "per_user": 2, "user_id": user.id}]
    assert hold_calls == [user.id]


def test_flow_never_touches_the_limits_for_a_non_microvm_backend(
    app, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    ensure_spy = Mock()
    hold_spy = Mock()
    monkeypatch.setattr(run_flow, "ensure_run_vm_limits_sync", ensure_spy)
    monkeypatch.setattr(run_flow, "hold_run_vm_slot", hold_spy)

    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    user = add_user(db)
    fake = FakeComputeBackend(
        statuses=IMMEDIATE_EXIT, health_response=UNSAFE_PROCESS_HEALTH
    )
    install_fake_backend(monkeypatch, fake)
    run = _queued_run(db, project, backend_row, user)

    _execute(run)

    ensure_spy.assert_not_called()
    hold_spy.assert_not_called()


def test_job_create_carries_run_max_duration_and_run_spec_user_id(
    app, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_flow.settings, "run_max_duration", 4242)

    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    user = add_user(db)
    fake = FakeComputeBackend(statuses=IMMEDIATE_EXIT)
    install_fake_backend(monkeypatch, fake)
    run = _queued_run(db, project, backend_row, user)

    spec = run_flow._load_spec(run.id)
    assert spec.user_id == user.id

    _execute(run)

    assert fake.created[0][1].max_duration_seconds == 4242
