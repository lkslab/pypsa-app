"""The report document: its row, its lock and its responses.

Imports nothing from the run side.
"""

from __future__ import annotations

import logging
import re
from datetime import UTC
from typing import TYPE_CHECKING, Any, TypedDict, cast

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from pypsa_app.backend.errors import (
    ConflictError,
    ErrorCode,
    NotFoundError,
    UnprocessableError,
)
from pypsa_app.backend.listing import FieldSpec, apply_filter_to_query, project_coercer
from pypsa_app.backend.models import Project, ProjectRole, Report, utcnow
from pypsa_app.backend.schemas.common import MessageResponse
from pypsa_app.backend.schemas.directive import (
    directive_networks,
    parse_chart_directives,
    parse_entity_ref_offsets,
)
from pypsa_app.backend.schemas.report import (
    REPORT_TEXT_MAX,
    ReportAppendResponse,
    ReportListItem,
    ReportResponse,
)
from pypsa_app.backend.services.access.policy import (
    effective_role,
    require,
    resolved_role,
    visible_projects_clause,
)
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence
    from datetime import datetime

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import User
    from pypsa_app.backend.services.access.policy import Access

logger = logging.getLogger(__name__)


class ReportConflictError(ConflictError):
    """The report changed since the caller opened it; carries the current report."""

    code = ErrorCode.REPORT_CONFLICT

    def __init__(self, current: ReportResponse) -> None:
        super().__init__("The report changed since you opened it.")
        self.current = current

    def extras(self) -> dict[str, Any]:
        return {"report": self.current.model_dump(mode="json")}


class ReportCandidate(TypedDict):
    slug: str
    name: str


def candidate_listing(candidates: list[ReportCandidate]) -> str:
    """The candidates as ``slug (name), ...``, ``none`` when empty."""
    return ", ".join(f"{c['slug']} ({c['name']})" for c in candidates) or "none"


class ReportNotFoundError(NotFoundError):
    """No report of the project has the slug, carrying the project's reports."""

    def __init__(self, slug: str, candidates: list[ReportCandidate]) -> None:
        super().__init__(
            f"No report '{slug}' in this project. "
            f"Reports: {candidate_listing(candidates)}."
        )
        self.candidates = candidates

    def extras(self) -> dict[str, Any]:
        return {"candidates": self.candidates}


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
    A list never needs the markdown body.
    """
    return ReportListItem(
        id=report.id,
        name=report.name,
        slug=report.slug,
        project_id=report.project_id,
        effective_role=resolved_role(access),
        created_at=report.created_at,
        updated_at=report.updated_at,
    )


def report_response(report: Report, access: Access) -> ReportResponse:
    """A report's full response, its markdown from the row."""
    return ReportResponse(
        id=report.id,
        name=report.name,
        slug=report.slug,
        project_id=report.project_id,
        markdown=report.markdown,
        effective_role=resolved_role(access),
        created_at=report.created_at,
        updated_at=report.updated_at,
    )


def report_network_paths(
    reports: Sequence[Report],
) -> dict[uuid.UUID, list[str]]:
    """Per report id, the network paths it draws on, in order of appearance.

    `::chart` directives carry their networks inline; a malformed one names
    none. A path whose record is gone stays listed: the reference is the
    report's own. The markdown is parsed per call, nothing is derived or stored.
    """
    result: dict[uuid.UUID, list[str]] = {}
    for report in reports:
        body = report.markdown
        found: list[tuple[int, str]] = [
            (chart.offset, path)
            for chart in parse_chart_directives(body)
            for path in directive_networks(chart.attrs)
        ]
        found.extend(
            (offset, ref)
            for offset, (kind, ref) in parse_entity_ref_offsets(body)
            if kind == "network"
        )
        found.sort(key=lambda pair: pair[0])
        result[report.id] = list(dict.fromkeys(path for _, path in found))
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


def load_report(db: Session, report_id: uuid.UUID) -> Report | None:
    """A report with its project's membership rows."""
    return (
        db.scalars(
            select(Report)
            .options(joinedload(Report.project).selectinload(Project.members))
            .where(Report.id == report_id)
        )
        .unique()
        .first()
    )


_SLUG_MAX = 240
_SLUG_ATTEMPTS = 3


def _slug_base(name: str) -> str:
    """The kebab-case slug of a name, ``report`` when nothing is left."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:_SLUG_MAX].strip("-")
    return slug or "report"


def _free_slug(db: Session, project_id: uuid.UUID, base: str) -> str:
    """``base``, or its lowest free ``-2``, ``-3``, ... suffix in the project."""
    taken = set(
        db.scalars(
            select(Report.slug).where(
                Report.project_id == project_id,
                Report.slug.startswith(base),
            )
        )
    )
    if base not in taken:
        return base
    n = 2
    while f"{base}-{n}" in taken:
        n += 1
    return f"{base}-{n}"


def add_report(db: Session, access: Access, name: str, markdown: str) -> Report:
    """Add a report row holding its markdown, without committing.

    The slug derives from the name, suffixed on a collision in the project. The
    flush assigns the id, so the caller's commit lands the row and a rollback
    drops it.
    """
    require(access, ProjectRole.EDITOR)
    base = _slug_base(name)
    for attempt in range(_SLUG_ATTEMPTS):
        report = Report(
            project_id=access.project.id,
            name=name,
            slug=_free_slug(db, access.project.id, base),
            markdown=markdown,
        )
        try:
            with db.begin_nested():
                db.add(report)
                db.flush()
        except IntegrityError:
            if attempt == _SLUG_ATTEMPTS - 1:
                raise
        else:
            return report
    raise AssertionError  # pragma: no cover


def project_reports(db: Session, access: Access) -> list[Report]:
    """The project's reports, newest first."""
    return list(
        db.scalars(
            select(Report)
            .where(Report.project_id == access.project.id)
            .order_by(Report.created_at.desc(), Report.id)
        )
    )


def report_candidates(db: Session, access: Access) -> list[ReportCandidate]:
    """The project's reports as slug and name, newest first."""
    return [{"slug": r.slug, "name": r.name} for r in project_reports(db, access)]


def resolve_report(db: Session, access: Access, slug: str) -> Report:
    """The project's report with ``slug``, else ``ReportNotFoundError``."""
    report = db.scalars(
        select(Report).where(
            Report.project_id == access.project.id, Report.slug == slug
        )
    ).first()
    if report is None:
        raise ReportNotFoundError(slug, report_candidates(db, access))
    return report


def create_report(
    db: Session, access: Access, name: str, markdown: str
) -> ReportResponse:
    """Create a report, returning its response."""
    report = add_report(db, access, name, markdown)
    db.commit()
    db.refresh(report)
    logger.info(
        "Report created",
        extra={"report_id": str(report.id), "created_by": access.user.username},
    )
    return report_response(report, access)


def lock_report(db: Session, report_id: uuid.UUID) -> bool:
    """Take the report row's write lock, False when the report is gone.

    A no-op ``UPDATE`` holding the row lock (Postgres) or write lock (SQLite)
    until the transaction ends. ``updated_at`` stays pinned, it is the save token.
    Writers that also touch run rows take this first; `runs` states the order.
    """
    return bool(
        cast(
            "CursorResult[Any]",
            db.execute(
                update(Report)
                .where(Report.id == report_id)
                .values(updated_at=Report.updated_at)
            ),
        ).rowcount
    )


def lock_and_refresh(db: Session, report: Report) -> Report:
    """Take the report's write lock and refresh it, `NotFoundError` when it is gone."""
    if not lock_report(db, report.id):
        db.rollback()
        msg = "Report not found"
        raise NotFoundError(msg)
    db.refresh(report)
    return report


def _write_locked(
    db: Session, report: Report, *, name: str | None, markdown: str | None
) -> Report:
    if name is not None:
        report.name = name
    if markdown is not None:
        report.markdown = markdown
    # A markdown-only save fires no onupdate, so stamp by hand.
    report.updated_at = utcnow()
    db.commit()
    db.refresh(report)
    return report


def check_length(name: str, value: str) -> None:
    """Raise `UnprocessableError` when ``value`` is past the report text limit."""
    if len(value) > REPORT_TEXT_MAX:
        msg = f"{name} must be 0 to {REPORT_TEXT_MAX} characters, got {len(value)}"
        raise UnprocessableError(msg)


def save_report(
    db: Session,
    access: Access,
    report: Report,
    *,
    expected: datetime | None,
    name: str | None,
    markdown: str | None,
) -> ReportResponse:
    """Whole-document save behind the ``updated_at`` token, checked under the row lock.

    A missing or stale ``expected`` raises `ReportConflictError` with the
    current report and nothing written. The check and the write share one
    lock, so a concurrent edit cannot slip between them.
    """
    require(access, ProjectRole.EDITOR)
    if markdown is not None:
        check_length("markdown", markdown)
    locked = lock_and_refresh(db, report)
    if expected is None or not is_current(locked, expected):
        current = ReportConflictError(report_response(locked, access))
        # End the transaction so the lock does not outlive the refusal.
        db.rollback()
        raise current
    _write_locked(db, locked, name=name, markdown=markdown)
    return report_response(locked, access)


def edit_report(
    db: Session, access: Access, report: Report, old: str, new: str
) -> ReportResponse:
    """Replace the one occurrence of ``old`` in the current text, under the row lock.

    No token: the text is re-read after the lock, so an edit composes with
    whatever was saved in between. An empty ``old`` matches only an empty
    document (the first write of a fresh report).
    """
    require(access, ProjectRole.EDITOR)
    check_length("old_string", old)
    check_length("new_string", new)
    locked = lock_and_refresh(db, report)
    text = locked.markdown
    count = int(text == "") if old == "" else text.count(old)
    if count == 0:
        db.rollback()
        msg = "old_string not found in the report"
        raise UnprocessableError(msg)
    if count > 1:
        db.rollback()
        msg = (
            f"old_string is not unique in the report ({count} matches), "
            "add more context"
        )
        raise UnprocessableError(msg)
    _write_locked(db, locked, name=None, markdown=text.replace(old, new, 1))
    return report_response(locked, access)


def append_report(
    db: Session, access: Access, report: Report, markdown: str
) -> ReportAppendResponse:
    """Append ``markdown`` to the body as a new block, under the row lock.

    The body is re-read after the lock, so an append composes with earlier saves.
    A block whose trimmed text already occurs in the body is a no-op.
    """
    require(access, ProjectRole.EDITOR)
    check_length("markdown", markdown)
    locked = lock_and_refresh(db, report)
    stored = locked.markdown
    if markdown.strip() in stored:
        db.rollback()
        return ReportAppendResponse(
            report=report_response(locked, access), appended=False
        )
    body = f"{stored.rstrip('\n')}\n\n{markdown}" if stored else markdown
    try:
        check_length("markdown", body)
    except UnprocessableError:
        db.rollback()
        raise
    _write_locked(db, locked, name=None, markdown=body)
    return ReportAppendResponse(report=report_response(locked, access), appended=True)


def delete_report(db: Session, access: Access, report: Report) -> MessageResponse:
    """Delete a report row, the ORM cascade removing its run rows."""
    require(access, ProjectRole.EDITOR)
    lock_report(db, report.id)
    db.delete(report)
    db.commit()
    return MessageResponse(message="Report deleted")
