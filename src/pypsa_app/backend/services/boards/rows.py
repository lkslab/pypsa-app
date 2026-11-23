"""Board row operations that need nothing beyond the table."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import delete

from pypsa_app.backend.models import BoardEntry

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.boards import ScopeKind

__all__ = ["drop_board"]


def drop_board(
    db: Session, project_id: uuid.UUID, kind: ScopeKind, scope_id: str
) -> None:
    """Delete every stored row of one board, leaving the commit to the caller."""
    db.execute(
        delete(BoardEntry).where(
            BoardEntry.project_id == project_id,
            BoardEntry.scope_kind == kind,
            BoardEntry.scope_id == scope_id,
        )
    )
