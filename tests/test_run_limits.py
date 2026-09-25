"""Tests for the Prefect global concurrency limits that queue runs.

`ensure_run_limits`/`hold_run_slots` are exercised directly against the
session's real Prefect API harness first, then through the run flow itself
(`FakeComputeBackend` reporting the `microvm` runtime) to prove the flow
actually holds its slots around launch+monitor rather than just calling into a
mocked seam.
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from contextlib import contextmanager
from typing import TYPE_CHECKING

import pytest
from prefect import get_client
from prefect.concurrency.asyncio import ConcurrencySlotAcquisitionError
from prefect.exceptions import ObjectNotFound
from pydantic import ValidationError

from pypsa_app.backend.models import (
    BackendType,
    Project,
    Run,
    RunStatus,
    SnakedispatchBackend,
)
from pypsa_app.backend.services.projects.workdir import project_dir
from pypsa_app.backend.services.runs.limits import (
    RUN_VM_SLOTS_LIMIT,
    ensure_run_limits,
    hold_run_slots,
    project_run_limit,
)
from pypsa_app.backend.settings import SERVER_ONLY_FIELDS, Settings
from pypsa_app.backend.tasks import run_flow
from snakedispatch.models import HealthResponse, JobStatusResponse
from tests.helpers.compute import FakeComputeBackend, install_fake_backend
from tests.helpers.flows import new_flow_run

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.prefect

WORKFLOW_URL = "https://example.invalid/workflow.git"

MICROVM_HEALTH = HealthResponse(status="ok", transport=True, runtime="microvm")
UNSAFE_PROCESS_HEALTH = HealthResponse(
    status="ok", transport=True, runtime="unsafe-process"
)

# A single terminal entry. FakeComputeBackend holds on the last entry once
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


async def test_ensure_run_limits_creates_both_limits_and_is_idempotent() -> None:
    project_id = uuid.uuid4()

    await ensure_run_limits(slots=2, project_id=project_id)

    slots_limit = await _read_limit(RUN_VM_SLOTS_LIMIT)
    project_limit = await _read_limit(project_run_limit(project_id))
    assert slots_limit.limit == 2
    assert slots_limit.active is True
    assert project_limit.limit == 1

    # Calling again with the same values is a no-op, not a second limit.
    await ensure_run_limits(slots=2, project_id=project_id)
    assert (await _read_limit(RUN_VM_SLOTS_LIMIT)).limit == 2


async def test_ensure_run_limits_lowers_an_existing_limit() -> None:
    project_id = uuid.uuid4()
    await ensure_run_limits(slots=2, project_id=project_id)

    await ensure_run_limits(slots=1, project_id=project_id)

    assert (await _read_limit(RUN_VM_SLOTS_LIMIT)).limit == 1
    assert (await _read_limit(project_run_limit(project_id))).limit == 1


async def test_ensure_run_limits_without_a_project_only_touches_shared_limit() -> None:
    """The lifespan's own call shape, no per-project limit to size yet."""
    await ensure_run_limits(slots=4)

    assert (await _read_limit(RUN_VM_SLOTS_LIMIT)).limit == 4


def test_hold_run_slots_blocks_a_second_holder_until_the_first_releases() -> None:
    project_a, project_b = uuid.uuid4(), uuid.uuid4()

    asyncio.run(ensure_run_limits(slots=1, project_id=project_a))
    asyncio.run(ensure_run_limits(slots=1, project_id=project_b))

    first_acquired = threading.Event()
    release_first = threading.Event()
    second_acquired = threading.Event()

    def _hold_first() -> None:
        with hold_run_slots(project_a, vm=True):
            first_acquired.set()
            release_first.wait(timeout=10)

    def _hold_second() -> None:
        with hold_run_slots(project_b, vm=True):
            second_acquired.set()

    t1 = threading.Thread(target=_hold_first)
    t2 = threading.Thread(target=_hold_second)
    t1.start()
    assert first_acquired.wait(timeout=10)
    t2.start()

    # The shared "run-vm-slots" limit is at 1, so the second holder must
    # still be blocked behind the first, even though its own project's lock
    # is free.
    time.sleep(0.2)
    assert not second_acquired.is_set()

    release_first.set()
    t1.join(timeout=10)
    assert second_acquired.wait(timeout=10)
    t2.join(timeout=10)


def test_hold_run_slots_serializes_one_project_without_a_vm() -> None:
    """The project lock alone queues a same-project run on any runtime."""
    project_id = uuid.uuid4()
    asyncio.run(ensure_run_limits(project_id=project_id))

    first_acquired = threading.Event()
    release_first = threading.Event()
    second_acquired = threading.Event()

    def _hold_first() -> None:
        with hold_run_slots(project_id, vm=False):
            first_acquired.set()
            release_first.wait(timeout=10)

    def _hold_second() -> None:
        with hold_run_slots(project_id, vm=False):
            second_acquired.set()

    t1 = threading.Thread(target=_hold_first)
    t2 = threading.Thread(target=_hold_second)
    t1.start()
    assert first_acquired.wait(timeout=10)
    t2.start()

    time.sleep(0.2)
    assert not second_acquired.is_set()

    release_first.set()
    t1.join(timeout=10)
    assert second_acquired.wait(timeout=10)
    t2.join(timeout=10)


def test_hold_run_slots_two_holders_overlap_when_capacity_allows_it() -> None:
    """The counterpart to the blocking test above. Two projects, each with
    their own per-project headroom, both hold the shared limit at once once its
    capacity allows it (2), rather than queuing behind one another."""
    project_a, project_b = uuid.uuid4(), uuid.uuid4()
    asyncio.run(ensure_run_limits(slots=2, project_id=project_a))
    asyncio.run(ensure_run_limits(slots=2, project_id=project_b))

    both_acquired = threading.Event()
    acquired = set()
    release = threading.Event()
    lock = threading.Lock()

    def _hold(project_id: uuid.UUID, key: str) -> None:
        with hold_run_slots(project_id, vm=True):
            with lock:
                acquired.add(key)
                if len(acquired) == 2:
                    both_acquired.set()
            release.wait(timeout=10)

    t1 = threading.Thread(target=_hold, args=(project_a, "a"))
    t2 = threading.Thread(target=_hold, args=(project_b, "b"))
    t1.start()
    t2.start()

    assert both_acquired.wait(timeout=10)
    release.set()
    t1.join(timeout=10)
    t2.join(timeout=10)


def test_hold_run_slots_raises_when_the_project_limit_is_missing() -> None:
    project_id = uuid.uuid4()
    asyncio.run(_delete_limit(project_run_limit(project_id)))

    with (
        pytest.raises(ConcurrencySlotAcquisitionError),
        hold_run_slots(project_id, vm=False),
    ):
        pytest.fail("should never enter the block")


# --- settings ------------------------------------------------------------


def test_run_vm_slots_is_server_only() -> None:
    assert "run_vm_slots" in SERVER_ONLY_FIELDS


def test_run_vm_slots_rejects_zero() -> None:
    with pytest.raises(ValidationError):
        Settings(run_vm_slots=0)


# --- the run flow's own use of the slot ---------------------------------


@pytest.fixture
def app(app_factory):
    """A migrated database plus the admin user, no HTTP router needed."""
    return app_factory()


def _project(db: Session) -> Project:
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}")
    db.add(project)
    db.commit()
    return project


def _make_clone_dir(project: Project) -> None:
    (project_dir(project) / ".git").mkdir(parents=True, exist_ok=True)


def _backend(db: Session) -> SnakedispatchBackend:
    suffix = uuid.uuid4().hex[:6]
    backend = SnakedispatchBackend(
        name=f"b-{suffix}",
        type=BackendType.LAUNCHER,
        url=f"http://backend-{suffix}.invalid",
        is_active=True,
    )
    db.add(backend)
    db.commit()
    return backend


def _queued_run(db: Session, project: Project, backend: SnakedispatchBackend) -> Run:
    flow_run = new_flow_run(run_flow.run_workflow_flow)
    run = Run(
        id=flow_run.id,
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


@pytest.mark.parametrize(
    ("health", "slots"),
    [(MICROVM_HEALTH, 3), (UNSAFE_PROCESS_HEALTH, None)],
    ids=["microvm", "unsafe-process"],
)
def test_flow_holds_the_project_lock_and_a_vm_slot_only_on_microvm(
    app,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    health: HealthResponse,
    slots: int | None,
) -> None:
    """`_launch_and_monitor` wires the flow to the real `limits` seam.
    `ensure_run_limits_sync` upserts with the run's own settings, and
    `hold_run_slots` wraps launch+monitor for the run's project.

    Actual cross-run serialization/overlap is proven directly against
    `hold_run_slots` above: two *real* Prefect flow runs executed
    concurrently in one process serialize on Prefect's own shared
    sync-to-async bridge the moment either flow body blocks inside a
    `with hold_run_slots(...)` span, regardless of the limit's capacity. That
    is a property of running two flows in one test process, never of
    production, so a wall-clock proof at this level could not show overlap.
    """
    monkeypatch.setattr(run_flow.settings, "run_vm_slots", 3)
    ensure_calls: list[dict[str, object]] = []
    real_ensure = run_flow.ensure_run_limits_sync

    def _spy_ensure(**kwargs: object) -> None:
        ensure_calls.append(kwargs)
        real_ensure(**kwargs)

    hold_calls: list[tuple[uuid.UUID, bool]] = []
    real_hold = run_flow.hold_run_slots

    @contextmanager
    def _spy_hold(project_id: uuid.UUID, *, vm: bool):
        hold_calls.append((project_id, vm))
        with real_hold(project_id, vm=vm):
            yield

    monkeypatch.setattr(run_flow, "ensure_run_limits_sync", _spy_ensure)
    monkeypatch.setattr(run_flow, "hold_run_slots", _spy_hold)

    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    fake = FakeComputeBackend(statuses=IMMEDIATE_EXIT, health_response=health)
    install_fake_backend(monkeypatch, fake)
    run = _queued_run(db, project, backend_row)

    _execute(run)

    assert ensure_calls == [{"slots": slots, "project_id": project.id}]
    assert hold_calls == [(project.id, health.runtime == "microvm")]


def test_job_create_carries_run_max_duration_and_run_spec_project_id(
    app, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_flow.settings, "run_max_duration", 4242)

    project = _project(db)
    _make_clone_dir(project)
    backend_row = _backend(db)
    fake = FakeComputeBackend(statuses=IMMEDIATE_EXIT)
    install_fake_backend(monkeypatch, fake)
    run = _queued_run(db, project, backend_row)

    spec = run_flow._load_spec(run.id)
    assert spec.project_id == project.id

    _execute(run)

    assert fake.created[0][1].max_duration_seconds == 4242
