"""The boards service: read a board, place charts on it, remove and restore entries.

Writes need the editor role and touch only `board_entries`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import BoardEntry, ProjectRole
from pypsa_app.backend.models.boards import EntryOrigin
from pypsa_app.backend.schemas.boards import Board, PlacedEntry
from pypsa_app.backend.schemas.charts import is_file_bound
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.boards.merge import fingerprint, merge
from pypsa_app.backend.services.charts.profile import network_catalogue
from pypsa_app.backend.services.charts.render import render_chart_response
from pypsa_app.backend.services.networks.records import network_name, require_network
from pypsa_app.backend.workdir.record import record_version

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.boards import (
        BoardFigure,
        PlaceItem,
        ScopeKind,
    )
    from pypsa_app.backend.schemas.catalogue import CatalogueEntry
    from pypsa_app.backend.schemas.charts import ChartDefinition
    from pypsa_app.backend.services.access.policy import Access

__all__ = ["PlacedEntry", "board", "place_charts", "remove_entry", "restore_entry"]


class _Scope:
    """One board's address, with its catalogue and stored rows."""

    def __init__(
        self, db: Session, access: Access, kind: ScopeKind, scope_id: str
    ) -> None:
        self.db = db
        self.project_id = access.project.id
        self.kind = kind
        self.scope_id = scope_id
        self.record: Path = require_network(access.project, scope_id)
        self.entries: list[CatalogueEntry] = network_catalogue(
            self.record, scope_id
        ).entries
        self.catalogue = {e.slug: e for e in self.entries if e.definition is not None}

    def rows(self) -> list[BoardEntry]:
        return list(
            self.db.scalars(
                select(BoardEntry).where(
                    BoardEntry.project_id == self.project_id,
                    BoardEntry.scope_kind == self.kind,
                    BoardEntry.scope_id == self.scope_id,
                )
            )
        )

    def next_position(self) -> int:
        top = self.db.scalar(
            select(func.max(BoardEntry.position)).where(
                BoardEntry.project_id == self.project_id,
                BoardEntry.scope_kind == self.kind,
                BoardEntry.scope_id == self.scope_id,
            )
        )
        return 0 if top is None else top + 1

    def new_row(self, **fields: object) -> BoardEntry:
        row = BoardEntry(
            project_id=self.project_id,
            scope_kind=self.kind,
            scope_id=self.scope_id,
            position=self.next_position(),
            **fields,
        )
        self.db.add(row)
        self.db.flush()
        return row

    def board(self) -> Board:
        figures, hidden = merge(self.entries, self.rows())
        skipped = sorted(
            (e for e in self.entries if e.skipped is not None),
            key=lambda e: e.skipped != "UNSOLVED",
        )
        return Board(
            scope_kind=self.kind,
            scope_id=self.scope_id,
            name=network_name(self.record, self.scope_id),
            version=record_version(self.record),
            figures=figures,
            hidden=hidden,
            skipped=skipped,
        )


def board(db: Session, access: Access, kind: ScopeKind, scope_id: str) -> Board:
    """The board of the network `scope_id`: its figures, hidden slots and skips."""
    return _Scope(db, access, kind, scope_id).board()


def _placed(figure: BoardFigure, *, existing: bool) -> PlacedEntry:
    return PlacedEntry(
        entry_id=figure.entry_id,
        title=figure.title,
        gist=figure.gist,
        origin=figure.origin,
        existing=existing,
    )


def _validate(scope: _Scope, access: Access, items: list[PlaceItem]) -> None:
    """Pass 1: refuse the whole batch on the first bad item, writing nothing."""
    known = set(scope.catalogue) | {str(r.id) for r in scope.rows() if r.slug is None}
    for index, item in enumerate(items):
        if is_file_bound(item.definition):
            msg = (
                "place_charts draws network charts; an input figure lives in chat "
                "and reports"
            )
            raise UnprocessableError(msg)
        render_chart_response(access.project, item.definition)
        if scope.scope_id not in item.definition.networks:
            msg = f"Item {index} does not draw the network {scope.scope_id!r}."
            raise UnprocessableError(msg)
        replace = item.replace
        if replace is not None and replace not in known:
            msg = f"Item {index} replaces {replace!r}, which is not on the board."
            raise NotFoundError(msg)


def _place_one(
    scope: _Scope, item: PlaceItem, message_id: uuid.UUID | None
) -> PlacedEntry:
    """Pass 2 for one item, against the board as the earlier items left it."""
    rows = scope.rows()
    key = fingerprint(item.definition)
    figures, _ = merge(scope.entries, rows)

    for figure in figures:
        if figure.entry_id != item.replace and fingerprint(figure.definition) == key:
            return _placed(figure, existing=True)

    by_slug = {r.slug: r for r in rows if r.slug is not None}
    for slug, hide in by_slug.items():
        entry = scope.catalogue.get(slug)
        if (
            hide.definition is None
            and entry is not None
            and slug != item.replace
            and fingerprint(_drawn(entry)) == key
        ):
            scope.db.delete(hide)
            scope.db.flush()
            return _placed(_figure(scope, slug), existing=True)

    target = next((r for r in rows if str(r.id) == item.replace), None)
    kept = target or by_slug.get(item.replace or "")
    # A stored row the board no longer shows may still hold this fingerprint.
    for stale in rows:
        if stale.fingerprint == key and stale is not kept:
            if stale.slug is None:
                scope.db.delete(stale)
            else:
                stale.fingerprint = None
    scope.db.flush()

    fields = {
        "definition": item.definition.model_dump(mode="json"),
        "fingerprint": key,
        "caption": item.caption,
        "message_id": message_id,
    }
    if item.replace in scope.catalogue:
        entry_id = item.replace
        _write_slot(scope, entry_id, by_slug.get(entry_id), fields)
    elif target is not None:
        _update(target, fields)
        entry_id = str(target.id)
    else:
        row = scope.new_row(origin=EntryOrigin.ASKED, **fields)
        entry_id = str(row.id)
    scope.db.flush()
    return _placed(_figure(scope, entry_id), existing=False)


def _drawn(entry: CatalogueEntry) -> ChartDefinition:
    if entry.definition is None:
        raise AssertionError(entry.slug)
    return entry.definition


def _figure(scope: _Scope, entry_id: str) -> BoardFigure:
    figures, _ = merge(scope.entries, scope.rows())
    return next(f for f in figures if f.entry_id == entry_id)


def _update(row: BoardEntry, fields: dict[str, Any]) -> None:
    for name, value in fields.items():
        setattr(row, name, value)
    row.origin = EntryOrigin.ADJUSTED


def _write_slot(
    scope: _Scope, slug: str, row: BoardEntry | None, fields: dict[str, Any]
) -> None:
    """Point the catalogue slot `slug` at the placed definition, or back at its own."""
    if fields["fingerprint"] == fingerprint(_drawn(scope.catalogue[slug])):
        if row is not None:
            scope.db.delete(row)
    elif row is not None:
        _update(row, fields)
    else:
        scope.new_row(slug=slug, origin=EntryOrigin.ADJUSTED, **fields)


def place_charts(
    db: Session,
    access: Access,
    kind: ScopeKind,
    scope_id: str,
    items: list[PlaceItem],
    message_id: uuid.UUID | None,
) -> list[PlacedEntry]:
    """Put `items` on the board in order, all or none, and say what each became."""
    require(access, ProjectRole.EDITOR)
    scope = _Scope(db, access, kind, scope_id)
    try:
        _validate(scope, access, items)
        placed = [_place_one(scope, item, message_id) for item in items]
    except Exception:
        db.rollback()
        raise
    db.commit()
    return placed


def remove_entry(
    db: Session, access: Access, kind: ScopeKind, scope_id: str, entry_id: str
) -> Board:
    """Hide a catalogue slot or delete an appended row, then the new board."""
    require(access, ProjectRole.EDITOR)
    scope = _Scope(db, access, kind, scope_id)
    rows = scope.rows()
    figures, _ = merge(scope.entries, rows)
    figure = next((f for f in figures if f.entry_id == entry_id), None)
    if figure is None:
        msg = f"No entry {entry_id!r} on this board."
        raise NotFoundError(msg)
    if figure.slug is None:
        db.delete(next(r for r in rows if str(r.id) == entry_id))
    else:
        row = next((r for r in rows if r.slug == figure.slug), None)
        if row is None:
            scope.new_row(slug=figure.slug, origin=EntryOrigin.ADJUSTED)
        else:
            row.definition = None
            row.fingerprint = None
            row.caption = None
            row.message_id = None
    db.commit()
    return scope.board()


def restore_entry(
    db: Session, access: Access, kind: ScopeKind, scope_id: str, slug: str
) -> Board:
    """Un-hide the catalogue slot `slug`, then the new board."""
    require(access, ProjectRole.EDITOR)
    scope = _Scope(db, access, kind, scope_id)
    hide = next(
        (r for r in scope.rows() if r.slug == slug and r.definition is None), None
    )
    if hide is None:
        msg = f"No hidden entry {slug!r} on this board."
        raise NotFoundError(msg)
    db.delete(hide)
    db.commit()
    return scope.board()
