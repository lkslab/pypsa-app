"""Queue fetches into the store as `sync_datasets` tasks, one per version.

A task belongs to no project: the store serves them all. Every fetch shares
one job group, so they run one at a time and never compete with each other
for the link. A failed fetch is queued again after `RETRY_AFTER`, the same
rule the figure seeds follow.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

from sqlalchemy import select

from pypsa_app.backend.models import Task, TaskStatus
from pypsa_app.backend.services.datasets.errors import DatasetError
from pypsa_app.backend.services.datasets.fetch import resolve_version
from pypsa_app.backend.services.datasets.registry import DATASETS, dataset_spec
from pypsa_app.backend.services.datasets.store import present_files
from pypsa_app.backend.services.datasets.versions import (
    PinnedDefaults,
    pinned_defaults,
)
from pypsa_app.backend.services.runs.backends_file import load_backends_file
from pypsa_app.backend.services.tasks.queue import enqueue_task
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Iterable

    from sqlalchemy.orm import Session

__all__ = [
    "GROUP",
    "RETRY_AFTER",
    "fetching_versions",
    "queue_dataset_sync",
    "queue_missing",
    "sync_key",
]

GROUP: Final = "datasets"
RETRY_AFTER: Final = timedelta(minutes=10)
_OPEN: Final = (TaskStatus.QUEUED, TaskStatus.RUNNING)


def sync_key(name: str, version: str) -> str:
    """The idempotency key of fetching `name` at `version`."""
    digest = hashlib.sha256(f"{name}:{version}".encode()).hexdigest()[:32]
    return f"datasets:{digest}"


def _latest(db: Session, base: str) -> Task | None:
    """The newest fetch task of one version, any attempt."""
    return db.scalar(
        select(Task)
        .where(Task.idempotency_key.startswith(base, autoescape=True))
        .order_by(Task.created_at.desc())
        .limit(1)
    )


def queue_dataset_sync(db: Session, wanted: Iterable[tuple[str, str]]) -> list[Task]:
    """Queue a fetch of each (dataset, version) with none queued or running,
    returning the tasks now open for them. A version whose last fetch failed
    less than `RETRY_AFTER` ago is skipped; the caller asks only for versions
    it found missing, so a finished fetch never blocks a new one."""
    tasks: list[Task] = []
    for name, version in wanted:
        spec = dataset_spec(name)
        if spec is None:
            msg = f"the store keeps no dataset {name!r}"
            raise DatasetError(msg)
        base = sync_key(name, version)
        latest = _latest(db, base)
        if latest is not None and latest.status in _OPEN:
            tasks.append(latest)
            continue
        if (
            latest is not None
            and latest.status is TaskStatus.FAILED
            and latest.finished_at is not None
            and datetime.now(UTC) - latest.finished_at.replace(tzinfo=UTC) < RETRY_AFTER
        ):
            continue
        key = base if latest is None else f"{base}:{uuid.uuid4().hex[:8]}"
        tasks.append(
            enqueue_task(
                db,
                kind="sync_datasets",
                project=None,
                payload={"datasets": [{"name": name, "version": version}]},
                label=f"Fetch {spec.title} ({version})",
                idempotency_key=key,
                group_key=GROUP,
            )
        )
    return tasks


def fetching_versions(db: Session) -> set[tuple[str, str]]:
    """The (dataset, version) pairs a queued or running fetch holds."""
    rows = db.scalars(
        select(Task).where(Task.kind == "sync_datasets", Task.status.in_(_OPEN))
    )
    held: set[tuple[str, str]] = set()
    for task in rows:
        for entry in (task.payload or {}).get("datasets", []):
            held.add((str(entry.get("name")), str(entry.get("version"))))
    return held


def _has_backend() -> bool:
    try:
        return bool(load_backends_file(settings.backends_file_path))
    except DatasetError:
        raise
    except Exception:  # noqa: BLE001 - a broken backends file fetches nothing remote
        return False


def queue_missing(
    db: Session,
    names: Iterable[str] | None = None,
    *,
    defaults: PinnedDefaults | None = None,
) -> list[Task]:
    """Queue a fetch of every kept dataset (or of `names`) missing at its
    pinned version. A synthetic dataset is queued only when a backend that
    could hold it is configured."""
    pinned = defaults if defaults is not None else pinned_defaults()
    remote = _has_backend()
    wanted: list[tuple[str, str]] = []
    for name in names if names is not None else DATASETS:
        spec = dataset_spec(name)
        if spec is None or (spec.synthetic and not remote):
            continue
        try:
            version = resolve_version(spec, None, pinned)
        except DatasetError:
            continue
        if present_files(spec, version) is None:
            wanted.append((name, version))
    return queue_dataset_sync(db, wanted)
