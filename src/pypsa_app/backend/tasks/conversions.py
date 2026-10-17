"""Queueing network conversions, for the listing and for triggers without a request.

A project's network listing queues one conversion flow per due source, keyed by
the source's stat, so the same file in the same state is converted once however
often it is listed. An upload is queued once its file is staged, and lists as
converting until its flow run is final.
"""

from __future__ import annotations

import logging
import time
from pathlib import PurePosixPath
from typing import TYPE_CHECKING
from uuid import UUID

from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel import workdir
from pypsa_app.backend.models import Project
from pypsa_app.backend.schemas.network import NetworkEntry, ProjectNetworkListResponse
from pypsa_app.backend.services.networks.store import (
    drop_orphans,
    mark_interrupted,
    scan_project_networks,
)
from pypsa_app.backend.tasks.dispatch import (
    queue_flow,
    queue_task,
    read_flow_runs_by_ids,
)
from pypsa_app.backend.tasks.flows import (
    convert_network_flow,
    upload_network_flow,
    upload_network_from_url_flow,
)

if TYPE_CHECKING:
    from prefect.client.schemas.objects import FlowRun
    from sqlalchemy.orm import Session

    from pypsa_app.backend.kernel.workdir import ScannedSource
    from pypsa_app.backend.models import User
    from pypsa_app.backend.schemas.task import TaskQueuedResponse

logger = logging.getLogger(__name__)

# How long a staged upload may wait for its flow run to be recorded.
STAGED_GRACE = 3600.0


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
        # The attempt count keeps a retry from deduplicating against the failed flow.
        key = (
            f"network-convert:{project.id}:{source.path}"
            f":{source.size}:{source.mtime_ns}:{attempts}"
        )
        while True:
            flow_run = await queue_flow(
                convert_network_flow,
                idempotency_key=key,
                project_id=str(project.id),
                source_path=source.path,
            )
            state = flow_run.state
            if state is None or not state.is_final():
                break
            if not state.is_completed():
                # The conversion died without a verdict.
                await run_in_threadpool(mark_interrupted, project, source)
                break
            # The finished run left a record or verdict, so the record is gone since.
            key = f"{key}:{flow_run.id}"


async def list_networks(db: Session, project: Project) -> ProjectNetworkListResponse:
    """The project's networks, queueing a conversion for each due source."""

    def _scan() -> tuple[list[NetworkEntry], list[ScannedSource]]:
        live = workdir.live_run(db, project) is not None
        listing = scan_project_networks(project, live=live)
        if not live:
            drop_orphans(project, listing)
        return listing.entries, listing.to_queue

    entries, to_queue = await run_in_threadpool(_scan)
    await _queue(project, to_queue)
    uploading = await _uploading(project)
    return ProjectNetworkListResponse(
        data=sorted([*entries, *uploading], key=lambda entry: entry.path)
    )


async def _uploading(project: Project) -> list[NetworkEntry]:
    """Entries for the uploads still converting, dropping any whose flow run ended.

    A flow run that ended without cleaning up (a crash) leaves its staging
    behind, and this is where it is collected.
    """
    staged = await run_in_threadpool(workdir.list_staged_uploads, project)
    flow_run_ids = [UUID(upload.flow_run_id) for upload in staged if upload.flow_run_id]
    flow_runs: dict[UUID, FlowRun] | None = {}
    if flow_run_ids:
        try:
            flow_runs = await read_flow_runs_by_ids(flow_run_ids)
        except Exception:
            # Best effort: an unreachable Prefect leaves every upload converting.
            logger.warning(
                "Could not read the flow runs of staged uploads",
                extra={"project_id": str(project.id)},
                exc_info=True,
            )
            flow_runs = None
    now = time.time()
    entries: list[NetworkEntry] = []
    for upload in staged:
        flow_run = (
            flow_runs.get(UUID(upload.flow_run_id))
            if flow_runs is not None and upload.flow_run_id
            else None
        )
        # No flow run was queued within the grace period, or Prefect forgot it.
        orphaned = flow_runs is not None and (
            (upload.flow_run_id is None and now - upload.staged_at > STAGED_GRACE)
            or (upload.flow_run_id is not None and flow_run is None)
        )
        if orphaned or (
            flow_run is not None and flow_run.state and flow_run.state.is_final()
        ):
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
    """Queue the conversion of a staged upload, from the file or from `url`.

    A flow that cannot be queued takes the staging down with it.
    """
    try:
        if url is None:
            queued = await queue_task(
                upload_network_flow,
                owner=owner,
                db=db,
                label="Upload network",
                project_id=str(project.id),
                upload_id=upload_id,
            )
        else:
            queued = await queue_task(
                upload_network_from_url_flow,
                owner=owner,
                db=db,
                label="Upload network from URL",
                project_id=str(project.id),
                upload_id=upload_id,
                url=url,
            )
    except Exception:
        await run_in_threadpool(workdir.drop_staged_upload, project, upload_id)
        raise
    await run_in_threadpool(
        workdir.set_staged_upload_flow, project, upload_id, queued.task_id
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
