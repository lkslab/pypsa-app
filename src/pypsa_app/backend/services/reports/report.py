"""Reports: owns the row+file invariant, plus response assembly.

The row carries metadata and the concurrency token. The markdown body lives in
a workdir file (`kernel.workdir.report_file_path`), read only where a caller
actually needs the text. Create, save and delete all touch both the row and
the file, so they live here rather than in the routes, which stay thin
dependency/response wiring.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.orm import joinedload

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.filters import FieldSpec, apply_filter_to_query, project_coercer
from pypsa_app.backend.kernel.workdir import (
    delete_report_file,
    delete_report_outputs,
    read_report_file,
    write_report_file,
)
from pypsa_app.backend.models import Project, Report, utcnow
from pypsa_app.backend.policy import effective_role, visible_projects_clause
from pypsa_app.backend.schemas.report import ReportListItem, ReportResponse
from pypsa_app.backend.services.charts.directive import parse_chart_directives
from pypsa_app.backend.services.charts.store import charts_by_id
from pypsa_app.backend.services.figures.bundles import (
    parse_figure_directives,
    read_bundle_metas,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.utils.refs import parse_entity_ref_offsets

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from datetime import datetime

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import ProjectRole, User
    from pypsa_app.backend.policy import Access
    from pypsa_app.backend.services.reports.cell_runs import ReportRunRegistry

logger = logging.getLogger(__name__)


class ReportSnippetNotFoundError(DomainError):
    """Refused: an edit's ``old_string`` matches nothing in the report."""

    status_code = 422

    def __init__(self) -> None:
        super().__init__("old_string not found in the report")


class ReportSnippetNotUniqueError(DomainError):
    """Refused: an edit's ``old_string`` matches more than once."""

    status_code = 422

    def __init__(self, count: int) -> None:
        super().__init__(
            f"old_string is not unique in the report ({count} matches), "
            "add more context"
        )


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


class ReportSaveConflictError(DomainError):
    """The report changed since the caller opened it."""

    status_code = 409

    def __init__(self, current: ReportResponse) -> None:
        super().__init__("This report changed since you opened it.")
        self.current = current

    def body(self) -> dict[str, Any]:
        return {
            "detail": {
                "message": self.detail,
                "report": self.current.model_dump(mode="json"),
            }
        }


def list_visible_reports(
    db: Session, user: User, filter_q: str | None
) -> list[ReportListItem]:
    """Reports the user can see, newest first, optionally filtered."""
    visible_enabled = settings.sharing_instance_visible_enabled
    query = (
        select(Report)
        .join(Project, Report.project_id == Project.id)
        .options(joinedload(Report.project).selectinload(Project.members))
        .where(visible_projects_clause(user, instance_visible_enabled=visible_enabled))
    )
    query = apply_filter_to_query(
        query, filter_q, {"project": FieldSpec(Report.project_id, project_coercer)}
    )
    reports = db.scalars(query.order_by(Report.updated_at.desc())).unique().all()
    return [
        report_list_item(
            r,
            effective_role(user, r.project, instance_visible_enabled=visible_enabled),
        )
        for r in reports
    ]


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
    db: Session,
    project: Project,
    reports: Sequence[Report],
    network_ids: set[uuid.UUID],
) -> dict[uuid.UUID, list[uuid.UUID]]:
    """Per report id, the project networks it draws on, in order of appearance.

    `::chart` directives resolve through the chart store. The `::figure` leg
    stays until the figure bundles are removed.
    """
    bodies = {r.id: read_report_file(project, r.id) for r in reports}
    chart_directives = {
        rid: parse_chart_directives(body) for rid, body in bodies.items()
    }
    charts = charts_by_id(
        db, {cid for ds in chart_directives.values() for _, cid in ds}
    )
    directives = {rid: parse_figure_directives(body) for rid, body in bodies.items()}
    figure_ids = {fid for ds in directives.values() for _, fid in ds}
    metas = read_bundle_metas(project, figure_ids)
    result: dict[uuid.UUID, list[uuid.UUID]] = {}
    for report_id, body in bodies.items():
        found: list[tuple[int, uuid.UUID]] = []
        for offset, figure_id in directives[report_id]:
            meta = metas.get(figure_id)
            if meta is not None and meta.networks != "custom":
                found.extend((offset, nid) for nid in meta.networks)
        for offset, chart_id in chart_directives[report_id]:
            chart = charts.get(chart_id)
            if chart is not None and chart.project_id == project.id:
                found.extend(
                    (offset, nid)
                    for raw in chart.network_ids
                    if (nid := _uuid_or_none(raw)) is not None
                )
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


def lock_report(db: Session, report_id: uuid.UUID) -> Report:
    """Re-read the report row under ``SELECT ... FOR UPDATE``.

    ``populate_existing`` refreshes an instance the session already holds, so
    the caller sees the committed state, not a stale copy. SQLite ignores the
    clause and its single writer serialises the same way.
    """
    return db.execute(
        select(Report)
        .where(Report.id == report_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one()


def _write_locked(
    db: Session, report: Report, *, name: str | None, markdown: str | None
) -> Report:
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


def save_report(
    db: Session,
    report: Report,
    *,
    expected: datetime | None,
    name: str | None,
    markdown: str | None,
    conflict: Callable[[Report], Exception],
) -> Report:
    """Whole-document save behind the ``updated_at`` token, checked under the row lock.

    A missing or stale ``expected`` raises ``conflict(current_report)`` with
    nothing written. The check and the write share one lock, so a concurrent
    edit cannot slip between them.
    """
    locked = lock_report(db, report.id)
    if expected is None or not is_current(locked, expected):
        # End the transaction so the lock does not outlive the refusal.
        current = conflict(locked)
        db.rollback()
        raise current
    return _write_locked(db, locked, name=name, markdown=markdown)


def save_report_checked(
    db: Session,
    report: Report,
    access: Access,
    *,
    expected: datetime | None,
    name: str | None,
    markdown: str | None,
) -> ReportResponse:
    """`save_report` for the HTTP route, returning the saved report's response."""
    saved = save_report(
        db,
        report,
        expected=expected,
        name=name,
        markdown=markdown,
        conflict=lambda current: ReportSaveConflictError(
            report_response(current, access)
        ),
    )
    return report_response(saved, access)


def edit_report(db: Session, report: Report, old: str, new: str) -> Report:
    """Replace the one occurrence of ``old`` in the current text, under the row lock.

    No token: the text is re-read after the lock, so an edit composes with
    whatever was saved in between. An empty ``old`` matches only an empty
    document (the first write of a fresh report).
    """
    locked = lock_report(db, report.id)
    text = read_report_file(locked.project, locked.id)
    count = int(text == "") if old == "" else text.count(old)
    if count == 0:
        db.rollback()
        raise ReportSnippetNotFoundError
    if count > 1:
        db.rollback()
        raise ReportSnippetNotUniqueError(count)
    return _write_locked(db, locked, name=None, markdown=text.replace(old, new, 1))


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
