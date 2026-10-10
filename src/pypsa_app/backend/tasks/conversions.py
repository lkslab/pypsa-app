"""Queueing network conversions, for the listing and for triggers without a request.

A project's network listing queues one conversion flow per due source, keyed by
the source's stat, so the same file in the same state is converted once however
often it is listed.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.kernel import workdir
from pypsa_app.backend.models import Project
from pypsa_app.backend.services.networks.store import (
    mark_interrupted,
    scan_project_networks,
)
from pypsa_app.backend.tasks.dispatch import queue_flow
from pypsa_app.backend.tasks.flows import convert_network_flow

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.orm import Session

    from pypsa_app.backend.kernel.workdir import ScannedSource
    from pypsa_app.backend.schemas.network import NetworkEntry

logger = logging.getLogger(__name__)


async def _queue(project: Project, sources: list[ScannedSource]) -> None:
    for source in sources:
        key = (
            f"network-convert:{project.id}:{source.path}"
            f":{source.size}:{source.mtime_ns}"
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
            # A completed run (the flow fails on any error) left a record or a
            # verdict, so a due source means the record was removed afterwards:
            # convert again
            # under a key that chains off the finished run.
            key = f"{key}:{flow_run.id}"


async def list_networks(db: Session, project: Project) -> list[NetworkEntry]:
    """The project's networks, queueing a conversion for each due source."""

    def _scan() -> tuple[list[NetworkEntry], list[ScannedSource]]:
        live = workdir.live_run(db, project) is not None
        listing = scan_project_networks(project, live=live)
        return listing.entries, listing.to_queue

    entries, to_queue = await run_in_threadpool(_scan)
    await _queue(project, to_queue)
    return entries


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
            db.expunge(project)
            return project, listing.to_queue

    project, to_queue = await run_in_threadpool(_scan)
    await _queue(project, to_queue)
