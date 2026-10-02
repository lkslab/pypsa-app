"""Reports: owns the row+file invariant, plus response assembly.

The row carries metadata and the concurrency token. The markdown body lives in
a workdir file (`projects.workdir.report_file_path`), read only where a caller
actually needs the text. Create, save and delete all touch both the row and
the file, so they live here rather than in the routes, which stay thin
dependency/response wiring.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC
from typing import TYPE_CHECKING

from pypsa_app.backend.models import Report, utcnow
from pypsa_app.backend.referee.report import parse_entity_ref_offsets
from pypsa_app.backend.schemas.report import ReportListItem, ReportResponse
from pypsa_app.backend.services.figure_bundles import (
    parse_figure_directives,
    parse_figure_ids,
    read_bundle_metas,
)
from pypsa_app.backend.services.projects.workdir import (
    delete_report_file,
    delete_report_outputs,
    read_report_file,
    write_report_file,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from datetime import datetime

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, ProjectRole
    from pypsa_app.backend.policy import Access
    from pypsa_app.backend.services.report_runs import ReportRunRegistry

logger = logging.getLogger(__name__)


def _role(access: Access) -> ProjectRole:
    """``access.role`` is only ``None`` before any access check runs, which
    never happens here because every caller already resolved the access
    that reached this report.
    """
    role = access.role
    if role is None:  # pragma: no cover, access is always resolved by this point
        msg = "report response built without a resolved role"
        raise AssertionError(msg)
    return role


def report_list_item(report: Report, access: Access) -> ReportListItem:
    """A report's list entry, stamped with the access it was resolved under.
    No file read: a list never needs the markdown body.
    """
    return ReportListItem(
        id=report.id,
        name=report.name,
        project_id=report.project_id,
        effective_role=_role(access),
        created_at=report.created_at,
        updated_at=report.updated_at,
    )


def report_response(report: Report, access: Access) -> ReportResponse:
    """A report's full response, its markdown read from the workdir file."""
    return ReportResponse(
        id=report.id,
        name=report.name,
        project_id=report.project_id,
        markdown=read_report_file(report.project, report.id),
        effective_role=_role(access),
        created_at=report.created_at,
        updated_at=report.updated_at,
    )


def _uuid_or_none(raw: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(raw)
    except ValueError:
        return None


def report_network_ids(
    project: Project, reports: Sequence[Report], network_ids: set[uuid.UUID]
) -> dict[uuid.UUID, list[uuid.UUID]]:
    """Per report id, the project networks it draws on.

    The union, in first-appearance order, of the embedded figures'
    `meta.networks` and the inline `:network{id=...}` refs. Ids outside
    `network_ids` (other projects' or deleted networks, malformed ids) drop
    out. Each body is read once and each figure bundle once per call.
    """
    bodies = {r.id: read_report_file(project, r.id) for r in reports}
    figure_ids = {fid for body in bodies.values() for fid in parse_figure_ids(body)}
    metas = read_bundle_metas(project, figure_ids)
    result: dict[uuid.UUID, list[uuid.UUID]] = {}
    for report_id, body in bodies.items():
        found: list[tuple[int, uuid.UUID]] = []
        for offset, figure_id in parse_figure_directives(body):
            meta = metas.get(figure_id)
            if meta is not None and meta.networks != "custom":
                found.extend((offset, nid) for nid in meta.networks)
        for offset, (kind, raw) in parse_entity_ref_offsets(body):
            if kind == "network" and (parsed := _uuid_or_none(raw)) is not None:
                found.append((offset, parsed))
        found.sort(key=lambda pair: pair[0])
        ordered = dict.fromkeys(nid for _, nid in found)
        result[report_id] = [nid for nid in ordered if nid in network_ids]
    return result


def is_current(report: Report, token: datetime) -> bool:
    """Whether a client-echoed ``updated_at`` still matches the report's
    stored value.

    Stored naive-UTC, so a client that echoed the timestamp back with a zone
    would otherwise never match and every save would 409.
    """
    if token.tzinfo is not None:
        token = token.astimezone(UTC).replace(tzinfo=None)
    return token == report.updated_at


def create_report(db: Session, project: Project, name: str, markdown: str) -> Report:
    """Create a report row and its markdown file as one unit.

    Flushes first to assign the id inside the still-open transaction, writes
    the file, then commits — a file-write failure rolls the row back with it
    instead of leaving a committed row with no file behind it.
    """
    report = Report(project_id=project.id, name=name)
    db.add(report)
    db.flush()
    write_report_file(project, report.id, markdown)
    db.commit()
    db.refresh(report)
    return report


def save_report(
    db: Session, report: Report, *, name: str | None, markdown: str | None
) -> Report:
    """Apply a validated name/markdown update, then stamp and commit.

    The concurrency-token check and its 409 stay at the route (the sanctioned
    `HTTPException` site): by the time this runs the write has already been
    decided.
    """
    if name is not None:
        report.name = name
    if markdown is not None:
        write_report_file(report.project, report.id, markdown)
    # Stamped by hand rather than relying on the ORM's onupdate: a
    # markdown-only save touches no mapped column, so no UPDATE (and no
    # onupdate) would fire.
    report.updated_at = utcnow()
    db.commit()
    db.refresh(report)
    return report


async def delete_report(
    db: Session, report: Report, registry: ReportRunRegistry
) -> None:
    """Cancel any live run, then delete a report's row, commit, then its file.

    Project and id are captured before the delete: the ORM instance's
    attributes are unusable once it's gone from the session. The whole
    sequence -- cancel, row delete, commit, file removal -- runs under the
    report's own lock, not just the cancel: releasing it early would let a
    `start_run` queued behind it observe the row still present (or its files
    still on disk) and schedule a fresh run for a report this call is in the
    middle of removing (`start_run` also re-checks under the same lock that
    the report still exists, so a queued start that only reaches the front of
    the queue after this returns refuses cleanly instead). The file removal
    is best-effort: the row is already gone and committed by the time it
    runs, so a filesystem failure here (permissions, a vanished mount) must
    not turn an otherwise-successful delete into a 500 — it's logged instead.
    """
    project = report.project
    report_id = report.id
    async with registry.lock(report_id):
        await registry.cancel(report_id, mark="stopped")
        db.delete(report)
        db.commit()
        try:
            delete_report_file(project, report_id)
        except OSError:
            logger.warning(
                "Could not remove report file after deleting its row",
                extra={"report_id": str(report_id)},
                exc_info=True,
            )
        try:
            delete_report_outputs(project, report_id)
        except OSError:
            logger.warning(
                "Could not remove report outputs sidecar after deleting its row",
                extra={"report_id": str(report_id)},
                exc_info=True,
            )
