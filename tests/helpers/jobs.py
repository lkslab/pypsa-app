"""Run claimed jobs in-process, the test stand-in for the worker loop."""

import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager

import pytest

from pypsa_app.backend.claims import claim_job
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import JobKind
from pypsa_app.backend.tasks.task_job import execute_task

_EXECUTORS: dict[JobKind, Callable[[uuid.UUID], object]] = {"task": execute_task}


def drain_jobs(*, kinds: Sequence[JobKind] = ("task",)) -> int:
    """Claim every due job of ``kinds`` and execute it here, returning how many ran."""
    worker = uuid.uuid4()
    ran = 0
    while True:
        with new_session() as db:
            job = claim_job(db, kinds=kinds, claimed_by=worker)
            claimed = None if job is None else (job.kind, job.ref_id)
        if claimed is None:
            return ran
        kind, ref_id = claimed
        _EXECUTORS[kind](ref_id)  # type: ignore[index]
        ran += 1


def patch_run_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make a clone's project run-slot lease a no-op, so it needs no Prefect API."""
    from pypsa_app.backend.services.projects import workflow

    @contextmanager
    def _hold(_lease_id: uuid.UUID) -> Iterator[None]:
        yield

    monkeypatch.setattr(workflow, "ensure_run_limits_sync", lambda _project_id: None)
    monkeypatch.setattr(
        workflow, "acquire_run_slots", lambda _project_id, **_kw: uuid.uuid4()
    )
    monkeypatch.setattr(workflow, "hold_lease", _hold)
