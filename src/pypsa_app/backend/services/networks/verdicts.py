"""The verdict rows: why a source file is not listed as converting.

A verdict is valid for one stat of the source file.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import and_, delete, select
from sqlalchemy.exc import IntegrityError

from pypsa_app.backend.database import db_now
from pypsa_app.backend.models import NetworkSourceVerdict, SourceOrigin, VerdictKind

if TYPE_CHECKING:
    from collections.abc import Callable
    from datetime import datetime

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


def read_verdicts(db: Session, project: Project) -> dict[str, NetworkSourceVerdict]:
    """The project's verdicts keyed by source path."""
    rows = db.scalars(
        select(NetworkSourceVerdict).where(
            NetworkSourceVerdict.project_id == project.id
        )
    )
    verdicts = {row.path: row for row in rows}
    # Detached, so a later commit on the session does not expire them.
    for row in verdicts.values():
        db.expunge(row)
    return verdicts


def db_clock(db: Session) -> datetime:
    """The database clock, the one a verdict's `retry_at` is compared against."""
    return db.execute(select(db_now())).scalar_one()


def set_verdict(
    db: Session,
    project: Project,
    path: str,
    verdict: NetworkSourceVerdict | None,
    *,
    only_if: Callable[[NetworkSourceVerdict | None], bool] | None = None,
) -> None:
    """Record, or with `None` clear, the verdict on source `path`, skipped unless
    `only_if` holds under the lock."""
    stored = db.scalars(
        select(NetworkSourceVerdict)
        .where(
            NetworkSourceVerdict.project_id == project.id,
            NetworkSourceVerdict.path == path,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()
    if only_if is not None and not only_if(stored):
        db.rollback()
        return
    if stored is None and verdict is None:
        db.rollback()
        return
    if stored is not None:
        db.delete(stored)
        db.flush()
    if verdict is not None:
        verdict.project_id = project.id
        verdict.path = path
        db.add(verdict)
    try:
        db.commit()
    except IntegrityError:
        # Losing the concurrent-insert race is the refused compare-and-set.
        db.rollback()


def prune_verdicts(db: Session, project: Project, keep: set[str]) -> None:
    """Drop every verdict whose source path is not in `keep`, except failed uploads."""
    stmt = delete(NetworkSourceVerdict).where(
        NetworkSourceVerdict.project_id == project.id,
        ~and_(
            NetworkSourceVerdict.kind == VerdictKind.FAILED,
            NetworkSourceVerdict.origin == SourceOrigin.UPLOAD,
        ),
    )
    if keep:
        stmt = stmt.where(NetworkSourceVerdict.path.not_in(keep))
    db.execute(stmt)
    db.commit()
