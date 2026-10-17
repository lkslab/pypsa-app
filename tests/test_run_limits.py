"""Tests for the Prefect global concurrency limits that queue runs.

`ensure_run_limits` and the lease primitives (`acquire_run_slots`,
`hold_lease`, `renew_lease`, `release_lease`) are exercised directly against
the session's real Prefect API harness. The run flow's own use of
`_held_slots` (its lease persistence and the adoption takeover path) is
exercised in `test_run_flow.py` instead, next to the rest of the flow's tests.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from typing import TYPE_CHECKING

import pytest
from prefect import get_client
from prefect.client.schemas.actions import GlobalConcurrencyLimitUpdate
from prefect.concurrency.asyncio import ConcurrencySlotAcquisitionError
from prefect.exceptions import ObjectNotFound

from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    Project,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.runs import limits as limits_module
from pypsa_app.backend.services.runs.limits import (
    acquire_run_slots,
    ensure_run_limits,
    project_run_limit,
    release_lease,
    renew_lease,
)
from pypsa_app.backend.tasks import run_flow
from runner.models import JobStatusResponse
from tests.helpers.compute import FakeComputeBackend, install_fake_backend
from tests.helpers.flows import new_flow_run
from tests.helpers.git import mark_checkout
from tests.helpers.waiting import wait_for

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

pytestmark = pytest.mark.prefect

WORKFLOW_URL = "https://example.invalid/workflow.git"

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


async def test_ensure_run_limits_creates_only_the_project_limit_and_is_idempotent() -> (
    None
):
    project_id = uuid.uuid4()
    await _delete_limit("run-vm-slots")

    await ensure_run_limits(project_id)

    project_limit = await _read_limit(project_run_limit(project_id))
    assert project_limit.limit == 1
    assert project_limit.active is True
    # No host-wide VM limit exists any more, the exec host caps VMs itself.
    with pytest.raises(ObjectNotFound):
        await _read_limit("run-vm-slots")

    # Calling again is a no-op, not a second limit.
    await ensure_run_limits(project_id)
    assert (await _read_limit(project_run_limit(project_id))).limit == 1


async def test_ensure_run_limits_corrects_a_drifted_project_limit() -> None:
    project_id = uuid.uuid4()
    await ensure_run_limits(project_id)
    async with get_client() as client:
        await client.update_global_concurrency_limit(
            project_run_limit(project_id), GlobalConcurrencyLimitUpdate(limit=5)
        )

    await ensure_run_limits(project_id)

    assert (await _read_limit(project_run_limit(project_id))).limit == 1


async def test_ensure_run_limits_tolerates_a_concurrent_creator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two flows racing `ensure_run_limits` for the same fresh project both
    read `ObjectNotFound` and both try to create; the loser's create gets a
    409. This does not reproduce reliably as a genuine thread race against
    the real Prefect harness, so instead the client is patched to reproduce
    exactly what the race's loser would see: `ObjectNotFound` on read, then
    `ObjectAlreadyExists` on create. Red against the prior code, which let
    that 409 propagate and failed the run."""
    from prefect.client.orchestration import PrefectClient
    from prefect.exceptions import ObjectAlreadyExists

    project_id = uuid.uuid4()

    async def _read_not_found(self, *args, **kwargs):
        raise ObjectNotFound(http_exc=Exception("404"))

    async def _create_conflicts(self, *args, **kwargs):
        raise ObjectAlreadyExists(http_exc=Exception("409"))

    monkeypatch.setattr(
        PrefectClient, "read_global_concurrency_limit_by_name", _read_not_found
    )
    monkeypatch.setattr(
        PrefectClient, "create_global_concurrency_limit", _create_conflicts
    )

    # Must not raise: someone else winning the create race is success, not
    # an error, since every creator uses the same limit value for this name.
    await ensure_run_limits(project_id)


def test_acquire_run_slots_calls_on_wait_and_acquires_once_released(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second acquirer blocked on a held project lock calls `on_wait` at
    least twice while it waits, and finally acquires once the first lease is
    released."""
    monkeypatch.setattr(limits_module, "ACQUIRE_ATTEMPT_SECONDS", 0.05)
    project_id = uuid.uuid4()
    asyncio.run(ensure_run_limits(project_id))

    first_lease = acquire_run_slots(project_id, on_wait=lambda: None)

    wait_calls: list[None] = []
    acquired = threading.Event()
    second_lease_id = {}

    def _second() -> None:
        lease_id = acquire_run_slots(
            project_id, on_wait=lambda: wait_calls.append(None)
        )
        second_lease_id["id"] = lease_id
        acquired.set()

    t = threading.Thread(target=_second)
    t.start()

    wait_for(
        lambda: True if len(wait_calls) >= 2 else None,
        timeout=10,
        message="on_wait was not called at least twice while blocked",
    )
    assert not acquired.is_set()

    release_lease(first_lease)
    assert acquired.wait(timeout=10)
    t.join(timeout=10)
    release_lease(second_lease_id["id"])


def test_renew_lease_true_while_live_false_after_release() -> None:
    project_id = uuid.uuid4()
    asyncio.run(ensure_run_limits(project_id))

    lease_id = acquire_run_slots(project_id, on_wait=lambda: None)

    assert renew_lease(lease_id) is True

    release_lease(lease_id)

    assert renew_lease(lease_id) is False


def test_release_lease_twice_does_not_raise() -> None:
    project_id = uuid.uuid4()
    asyncio.run(ensure_run_limits(project_id))

    lease_id = acquire_run_slots(project_id, on_wait=lambda: None)

    release_lease(lease_id)
    release_lease(lease_id)


def test_acquire_run_slots_raises_when_the_project_limit_is_missing() -> None:
    project_id = uuid.uuid4()
    asyncio.run(_delete_limit(project_run_limit(project_id)))

    with pytest.raises(ConcurrencySlotAcquisitionError):
        acquire_run_slots(project_id, on_wait=lambda: None)


# --- the run flow's own use of the limits ---------------------------------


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
    mark_checkout(project_dir(project))


def _backend(db: Session) -> ComputeBackendRow:
    suffix = uuid.uuid4().hex[:6]
    backend = ComputeBackendRow(
        name=f"b-{suffix}",
        type=BackendType.SLURM_SSH,
        is_active=True,
    )
    db.add(backend)
    db.commit()
    return backend


def _queued_run(db: Session, project: Project, backend: ComputeBackendRow) -> Run:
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
