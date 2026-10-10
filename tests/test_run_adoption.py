"""Restart-survival acceptance: reconcile re-adopts a run whose flow died.

The local-mode scenario, without killing a subprocess: the job is created
directly on a real in-process ``LocalComputeBackend`` (only ``pixi`` faked,
prior art `test_compute_contract.py`), simulating a flow that launched and
then died with its worker. A RUNNING row with a stale heartbeat and no flow
run behind it is then reconciled: the live variant must end COMPLETED with a
complete app-side log once the poller has passed and the adoption flow it
dispatched has drained the job; the dead variant (no job ever created in the
workdir) must end CRASHED with the worker-lost reason.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    BackendType,
    ComputeBackendRow,
    Project,
    Run,
    RunStatus,
)
from pypsa_app.backend.services.runs import reconcile, storage
from pypsa_app.backend.services.runs.compute.local import LocalComputeBackend
from pypsa_app.backend.services.runs.status import (
    REASON_WORKER_LOST,
    TERMINAL_STATUSES,
)
from pypsa_app.backend.tasks import run_flow
from runner.backend import ShellBackend
from runner.config import RunnerConfig
from runner.models import JobCreate
from runner.transports.process import ProcessTransport
from tests.helpers.compute import install_fake_backend
from tests.helpers.git import git
from tests.helpers.waiting import wait_for
from tests.runner.fakes import write_fake_pixi

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

pytestmark = pytest.mark.prefect


@pytest.fixture
def app(app_factory):
    """A migrated database plus the admin user; no HTTP router needed."""
    return app_factory()


@pytest.fixture(autouse=True)
def _fast_monitor(monkeypatch: pytest.MonkeyPatch) -> None:
    """Poll the real job fast instead of at the production interval."""
    monkeypatch.setattr(run_flow, "MONITOR_INTERVAL", 0.05)


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    wd = tmp_path / "adopt-workdir"
    wd.mkdir(parents=True)
    git("init", cwd=wd)
    (wd / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    git("add", "-A", cwd=wd)
    git("commit", "-m", "initial", cwd=wd)
    return wd


@pytest.fixture
def make_local_backend(tmp_path: Path):
    """A real in-process local backend whose ``pixi`` is the scripted fake."""

    def _make(**pixi_kwargs: object) -> LocalComputeBackend:
        pixi_dir = tmp_path / "pixi_home"
        pixi_dir.mkdir(exist_ok=True)
        pixi = write_fake_pixi(pixi_dir, **pixi_kwargs)
        config = RunnerConfig(
            local_runtime="unsafe-process",
            pixi_path=str(pixi),
            launch_timeout=5.0,
        )
        return LocalComputeBackend(ShellBackend(ProcessTransport(), config))

    return _make


def _stale_running_run(db: Session, workdir: Path) -> Run:
    """A RUNNING row with no flow run behind it and a long-silent heartbeat,
    exactly what a restart leaves: registered project at ``workdir``, real
    backend row, ``created_at`` past the submit-visibility lag."""
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}", path=str(workdir))
    backend_row = ComputeBackendRow(
        name=f"b-{uuid.uuid4().hex[:6]}",
        type=BackendType.SLURM_SSH,
        is_active=True,
    )
    db.add_all([project, backend_row])
    db.commit()
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        backend_id=backend_row.id,
        workflow=str(workdir),
        status=RunStatus.RUNNING,
        callback_url="http://listener.invalid/hook",
    )
    db.add(run)
    db.commit()
    old = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=300)
    run.created_at = old
    run.heartbeat_at = old
    db.commit()
    return run


def _wait_until_terminal(run_id: uuid.UUID, timeout: float = 30.0) -> Run:
    def _settled() -> Run | None:
        with new_session() as db:
            row = db.get(Run, run_id)
            return row if row.status in TERMINAL_STATUSES else None

    return wait_for(_settled, timeout=timeout, message="run never settled")


async def test_reconcile_readopts_a_live_job_and_finishes_completed(
    db: Session, workdir: Path, make_local_backend, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = make_local_backend(lines=["adopted-line"], sleep=1.0)
    install_fake_backend(monkeypatch, backend)
    run = _stale_running_run(db, workdir)
    # The flow that died launched the job before it went: create it directly
    # with the run's own id, off the loop since the local adapter drives its
    # own event loop internally.
    await asyncio.to_thread(
        backend.create, str(run.id), JobCreate(workdir_path=str(workdir)), []
    )
    callbacks_fired: list[str] = []
    monkeypatch.setattr(
        run_flow,
        "send_pending",
        lambda p: p is not None and callbacks_fired.append(p.payload["status"]),
    )

    reconcile_callbacks = await reconcile.reconcile_runs()
    row = _wait_until_terminal(run.id)
    # The row settles on monitor's write; its callback follows only once
    # finalize has pulled the outputs, so wait for the callback itself.
    wait_for(
        lambda: callbacks_fired or None, timeout=30.0, message="callback never fired"
    )

    assert reconcile_callbacks == []  # the poller adopted, it settled nothing
    assert row.status is RunStatus.COMPLETED
    assert row.exit_code == 0
    log_text = storage.read_console_tail(run.id, 1 << 20)
    assert "adopted-line" in log_text
    # One fresh terminal transition, no duplicate write: the adoption flow's
    # monitor fired the callback once and finalize's guard held. The flow
    # sends it after committing the row, so wait for it rather than race it.
    wait_for(lambda: callbacks_fired or None, timeout=10, message="no callback")
    assert callbacks_fired == [RunStatus.COMPLETED.value]
    assert await reconcile.reconcile_runs() == []


async def test_reconcile_crashes_worker_lost_when_no_process_exists(
    db: Session, workdir: Path, make_local_backend, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = make_local_backend()
    install_fake_backend(monkeypatch, backend)
    run = _stale_running_run(db, workdir)  # no job ever created in the workdir

    callbacks = await reconcile.reconcile_runs()

    assert [cb.payload for cb in callbacks] == [
        {"run_id": str(run.id), "status": "CRASHED"}
    ]
    with new_session() as fresh:
        row = fresh.get(Run, run.id)
        assert row.status is RunStatus.CRASHED
        assert row.status_reason == REASON_WORKER_LOST
        assert row.completed_at is not None
