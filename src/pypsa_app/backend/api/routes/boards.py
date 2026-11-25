"""A project's boards: read, add a figure, reorder, hide a figure, restore a slot."""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from pypsa_app.backend.api.deps import Authorized, get_db, require_project
from pypsa_app.backend.models import Project
from pypsa_app.backend.schemas.boards import AddEntry, Board, BoardOrder, ScopeKind
from pypsa_app.backend.services import boards

router = APIRouter()

ScopeId = Annotated[str, Query()]


@router.get("/{project_id}/boards/{scope_kind}")
def get_board(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
    scope_kind: ScopeKind,
    scope_id: ScopeId,
) -> Board:
    """The board of a network or a run: figures, hidden slots and skipped entries."""
    return boards.board(db, auth.access, scope_kind, scope_id)


@router.delete("/{project_id}/boards/{scope_kind}/entries/{entry_id}")
def remove_board_entry(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
    scope_kind: ScopeKind,
    entry_id: str,
    scope_id: ScopeId,
) -> Board:
    """Hide a network catalogue slot or delete an appended entry, on a run too."""
    return boards.remove_entry(db, auth.access, scope_kind, scope_id, entry_id)


@router.post("/{project_id}/boards/{scope_kind}/restore")
def restore_board_entry(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
    scope_kind: ScopeKind,
    scope_id: ScopeId,
    slug: Annotated[str, Query()],
) -> Board:
    """Bring a hidden catalogue slot back; a run has none, so it answers 404."""
    return boards.restore_entry(db, auth.access, scope_kind, scope_id, slug)


@router.post("/{project_id}/boards/{scope_kind}/entries")
def add_board_entry(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
    scope_kind: ScopeKind,
    scope_id: ScopeId,
    body: AddEntry,
) -> Board:
    """Add a figure by hand; one the board already draws leaves it unchanged."""
    return boards.add_entry(db, auth.access, scope_kind, scope_id, body)


@router.put("/{project_id}/boards/{scope_kind}/order")
def reorder_board(
    auth: Annotated[Authorized[Project], Depends(require_project)],
    db: Annotated[Session, Depends(get_db)],
    scope_kind: ScopeKind,
    scope_id: ScopeId,
    body: BoardOrder,
) -> Board:
    """Store the appended entries in the given order, bottom layer first."""
    return boards.reorder(db, auth.access, scope_kind, scope_id, body.entry_ids)
