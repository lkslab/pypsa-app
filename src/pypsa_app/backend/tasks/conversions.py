"""Queueing network conversions, for the listing and for triggers without a request.

A project's network listing queues one conversion task per due source, keyed by the
source's stat so an unchanged file converts once. An upload is queued once its file is
staged and lists as converting until its task is final.
"""

from __future__ import annotations

import hashlib
import logging
import time
from pathlib import PurePosixPath
from typing import TYPE_CHECKING
from uuid import UUID

from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel import workdir
from pypsa_app.backend.models import Project, TaskStatus
from pypsa_app.backend.schemas.network import NetworkEntry, ProjectNetworkListResponse
from pypsa_app.backend.services.networks.currency import backfill_currency
from pypsa_app.backend.services.networks.store import (
    drop_orphans,
    mark_interrupted,
    scan_project_networks,
)
from pypsa_app.backend.services.tasks.queue import (
    TERMINAL,
    enqueue_task,
    queue_task,
    tasks_by_ids,
)
from pypsa_app.backend.tasks.annotations import queue_annotations
from pypsa_app.backend.tasks.figure_seed import queue_seeds

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.kernel.workdir import ScannedSource
    from pypsa_app.backend.models import User
    from pypsa_app.backend.schemas.task import TaskQueuedResponse

logger = logging.getLogger(__name__)

# How long a staged upload may wait for its task to be recorded.
STAGED_GRACE = 3600.0


def _convert_key(composite: str) -> str:
    """A fixed-length idempotency key, within `Task.idempotency_key`'s column."""
    return f"network-convert:{hashlib.sha256(composite.encode()).hexdigest()}"


def _enqueue_convert(
    project: Project, source: ScannedSource, key: str
) -> tuple[UUID, TaskStatus]:
    with new_session() as db:
        task = enqueue_task(
            db,
            kind="convert",
            project=project,
            payload={"project_id": str(project.id), "source_path": source.path},
            label=f"Convert {source.path}",
            idempotency_key=key,
        )
        return task.id, task.status


async def _queue(project: Project, sources: list[ScannedSource]) -> None:
    verdicts = await run_in_threadpool(workdir.read_network_state, project)
    for source in sources:
        verdict = verdicts.get(source.path)
        attempts = (
            verdict.attempts
            if verdict
            and (verdict.size, verdict.mtime_ns) == (source.size, source.mtime_ns)
            else 0
        )
        # The attempt count keeps a retry from deduplicating against the failed task.
        composite = (
            f"{project.id}:{source.path}:{source.size}:{source.mtime_ns}:{attempts}"
        )
        key = _convert_key(composite)
        while True:
            task_id, status = await run_in_threadpool(
                _enqueue_convert, project, source, key
            )
            if status not in TERMINAL:
                break
            if status is not TaskStatus.SUCCEEDED:
                # The conversion died without a verdict.
                await run_in_threadpool(mark_interrupted, project, source)
                break
            # The finished task left a record or verdict, so the record is gone since.
            composite = f"{composite}:{task_id}"
            key = _convert_key(composite)


async def list_networks(db: Session, project: Project) -> ProjectNetworkListResponse:
    """The project's networks, queueing a conversion for each due source."""

    def _scan() -> tuple[list[NetworkEntry], list[ScannedSource]]:
        live = workdir.live_run(db, project) is not None
        listing = scan_project_networks(project, live=live)
        if not live:
            drop_orphans(project, listing)
        # records converted before stamps carried a currency gain theirs, once
        backfill_currency(project, listing.entries)
        return listing.entries, listing.to_queue

    entries, to_queue = await run_in_threadpool(_scan)
    await _queue(project, to_queue)
    # the ready records' sector classification, once per record version,
    # then the solved ones' Results board seeding
    await run_in_threadpool(queue_annotations, project, entries)
    await run_in_threadpool(queue_seeds, project, entries)
    uploading = await _uploading(project)
    return ProjectNetworkListResponse(
        data=sorted([*entries, *uploading], key=lambda entry: entry.path)
    )


def _read_tasks(task_ids: list[UUID]) -> dict[UUID, TaskStatus]:
    with new_session() as db:
        return {t.id: t.status for t in tasks_by_ids(db, task_ids).values()}


async def _uploading(project: Project) -> list[NetworkEntry]:
    """Entries for the uploads still converting, collecting the staging of any whose
    task ended without cleaning up.
    """
    staged = await run_in_threadpool(workdir.list_staged_uploads, project)
    task_ids = [UUID(upload.task_id) for upload in staged if upload.task_id]
    statuses = await run_in_threadpool(_read_tasks, task_ids) if task_ids else {}
    now = time.time()
    entries: list[NetworkEntry] = []
    for upload in staged:
        status = statuses.get(UUID(upload.task_id)) if upload.task_id else None
        # No task was queued within the grace period, or its row is gone.
        orphaned = (
            upload.task_id is None and now - upload.staged_at > STAGED_GRACE
        ) or (upload.task_id is not None and status is None)
        if orphaned or (status is not None and status in TERMINAL):
            await run_in_threadpool(
                workdir.drop_staged_upload, project, upload.upload_id
            )
            continue
        entries.append(
            NetworkEntry(
                path=f"{workdir.UPLOADS_DIR}/{upload.filename}",
                state="converting",
                name=PurePosixPath(upload.filename).stem,
                origin="upload",
            )
        )
    return entries


async def queue_upload(
    db: Session,
    owner: User,
    project: Project,
    upload_id: str,
    *,
    url: str | None = None,
) -> TaskQueuedResponse:
    """Queue the conversion of a staged upload, from the file or from `url`, taking the
    staging down if it cannot be queued.
    """
    payload = {"project_id": str(project.id), "upload_id": upload_id}
    try:
        if url is None:
            queued = await queue_task(
                db,
                kind="upload",
                owner=owner,
                project=project,
                label="Upload network",
                payload=payload,
            )
        else:
            queued = await queue_task(
                db,
                kind="upload_url",
                owner=owner,
                project=project,
                label="Upload network from URL",
                payload={**payload, "url": url},
            )
    except Exception:
        await run_in_threadpool(workdir.drop_staged_upload, project, upload_id)
        raise
    await run_in_threadpool(
        workdir.set_staged_upload_task, project, upload_id, queued.task_id
    )
    return queued


async def queue_due_conversions(project_id: UUID) -> None:
    """Queue conversions for the project's new or changed network files.

    The entry point for triggers that have a project id and no request, such as
    a registration or a finished clone.
    """

    def _scan() -> tuple[Project, list[ScannedSource]]:
        with new_session() as db:
            project = db.get(Project, project_id)
            if project is None:
                msg = "Project not found"
                raise DomainError(msg, status_code=404)
            live = workdir.live_run(db, project) is not None
            listing = scan_project_networks(project, live=live)
            if not live:
                drop_orphans(project, listing)
            db.expunge(project)
            return project, listing.to_queue

    project, to_queue = await run_in_threadpool(_scan)
    await _queue(project, to_queue)
