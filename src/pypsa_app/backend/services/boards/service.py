"""The boards service: read a board, place charts on it, remove and restore entries.

Writes need the editor role and touch only `board_entries`.
"""

from __future__ import annotations

import hashlib
import uuid
from typing import TYPE_CHECKING, Any, NamedTuple

from sqlalchemy import func, select

from pypsa_app.backend.errors import NotFoundError, UnprocessableError
from pypsa_app.backend.models import BoardEntry, ProjectRole, Run
from pypsa_app.backend.models.boards import EntryOrigin
from pypsa_app.backend.schemas.boards import (
    AddEntry,
    Board,
    PlaceDefinition,
    PlacedEntry,
    PlaceEntry,
)
from pypsa_app.backend.schemas.charts import (
    CapacityMapChart,
    CompareChart,
    is_file_bound,
)
from pypsa_app.backend.services.access.policy import require
from pypsa_app.backend.services.boards.compare import run_members
from pypsa_app.backend.services.boards.merge import fingerprint, merge
from pypsa_app.backend.services.charts.compare_catalogue import (
    ComparedMember,
    compare_catalogue,
)
from pypsa_app.backend.services.charts.definition import bound_files, parse_definition
from pypsa_app.backend.services.charts.profile import (
    network_catalogue,
    record_profile,
)
from pypsa_app.backend.services.charts.render import render_chart_response
from pypsa_app.backend.services.networks.records import (
    network_name,
    optional_network,
    require_network,
)
from pypsa_app.backend.services.projects import files
from pypsa_app.backend.services.runs.live import run_label
from pypsa_app.backend.workdir.record import record_version

if TYPE_CHECKING:
    from collections.abc import Callable

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.boards import (
        BoardFigure,
        PlaceItem,
        ScopeKind,
    )
    from pypsa_app.backend.schemas.catalogue import CatalogueEntry
    from pypsa_app.backend.schemas.charts import ChartDefinition
    from pypsa_app.backend.services.access.policy import Access

__all__ = [
    "CompareView",
    "PlacedEntry",
    "add_entry",
    "board",
    "compare_view",
    "place_charts",
    "remove_entry",
    "reorder",
    "restore_entry",
]


class _Resolved(NamedTuple):
    scope_id: str
    entries: list[CatalogueEntry]
    name: str
    version: Callable[[], str]


def _resolve(
    db: Session,
    access: Access,
    kind: ScopeKind,
    scope_id: str,
    members: list[ComparedMember] | None = None,
) -> _Resolved:
    """Everything that differs per scope kind: catalogue, name and version.

    `members` hands a compare scope the run's members already resolved.
    """
    if kind == "network":
        record = require_network(access.project, scope_id)
        entries = network_catalogue(record, scope_id).entries
        return _Resolved(
            scope_id,
            entries,
            network_name(record, scope_id),
            lambda: record_version(record),
        )
    if kind == "map":
        project_id = str(access.project.id)
        if scope_id != project_id:
            msg = f"Map {scope_id!r} not found."
            raise NotFoundError(msg)
        return _Resolved(
            project_id,
            [],
            "Map",
            lambda: _files_version(db, access.project, "map", project_id),
        )
    run = _project_run(db, access.project, scope_id)
    run_id = str(run.id)
    if kind == "compare":
        found = run_members(db, access.project, run) if members is None else members
        return _Resolved(
            run_id,
            compare_catalogue(found),
            run_label(run),
            lambda: _compare_version(db, access.project, run_id, [m.id for m in found]),
        )
    return _Resolved(
        run_id,
        [],
        run_label(run),
        lambda: _files_version(db, access.project, "run", run_id),
    )


def _project_run(db: Session, project: Project, scope_id: str) -> Run:
    try:
        run_uuid = uuid.UUID(scope_id)
    except ValueError:
        msg = f"Run {scope_id!r} not found."
        raise NotFoundError(msg) from None
    run = db.scalar(select(Run).where(Run.id == run_uuid, Run.project_id == project.id))
    if run is None:
        msg = f"Run {scope_id!r} not found."
        raise NotFoundError(msg)
    return run


def _files_version(
    db: Session, project: Project, kind: ScopeKind, scope_id: str
) -> str:
    """A digest over every file a board's figures read.

    It also covers every network a capacity map binds.
    """
    rows = db.scalars(
        select(BoardEntry).where(
            BoardEntry.project_id == project.id,
            BoardEntry.scope_kind == kind,
            BoardEntry.scope_id == scope_id,
        )
    )
    definitions = [
        parse_definition(row.definition) for row in rows if row.definition is not None
    ]
    paths = {path for d in definitions for path in bound_files(d)}
    states = files.peek(db, project, sorted(paths))
    seen: list[tuple[object, ...]] = sorted(
        (s.path, s.state, s.size, s.mtime_ns) for s in states
    )
    networks = {
        n for d in definitions if isinstance(d, CapacityMapChart) for n in d.networks
    }
    for n in sorted(networks):
        record = optional_network(project, n)
        seen.append((n, None if record is None else record_version(record)))
    return hashlib.sha256(repr(seen).encode()).hexdigest()


def _compare_version(
    db: Session, project: Project, run_id: str, member_ids: list[str]
) -> str:
    """A digest over the member versions and the networks compare definitions bind."""
    rows = db.scalars(
        select(BoardEntry).where(
            BoardEntry.project_id == project.id,
            BoardEntry.scope_kind == "compare",
            BoardEntry.scope_id == run_id,
        )
    )
    ids = set(member_ids)
    for row in rows:
        if row.definition is not None:
            definition = parse_definition(row.definition)
            if isinstance(definition, CompareChart):
                ids.update(definition.networks)
    seen = []
    for network in sorted(ids):
        record = optional_network(project, network)
        version = "missing" if record is None else record_version(record)
        seen.append((network, version))
    return hashlib.sha256(repr(seen).encode()).hexdigest()


class _Scope:
    """One board's address, with its catalogue and stored rows."""

    def __init__(
        self,
        db: Session,
        access: Access,
        kind: ScopeKind,
        scope_id: str,
        members: list[ComparedMember] | None = None,
    ) -> None:
        self.db = db
        self.project_id = access.project.id
        self.kind = kind
        resolved = _resolve(db, access, kind, scope_id, members)
        self.scope_id = resolved.scope_id
        self.entries: list[CatalogueEntry] = resolved.entries
        self.name = resolved.name
        self.version = resolved.version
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
            name=self.name,
            version=self.version(),
            figures=figures,
            hidden=hidden,
            skipped=skipped,
        )


def board(db: Session, access: Access, kind: ScopeKind, scope_id: str) -> Board:
    """The board of a network, run or run comparison: figures, hidden slots, skips."""
    return _Scope(db, access, kind, scope_id).board()


class CompareView(NamedTuple):
    members: list[ComparedMember]
    board: Board


def compare_view(db: Session, access: Access, run_id: str) -> CompareView:
    """A run's compare members and board, from one walk of its records."""
    members = run_members(db, access.project, _project_run(db, access.project, run_id))
    return CompareView(members, _Scope(db, access, "compare", run_id, members).board())


def _placed(figure: BoardFigure, *, existing: bool) -> PlacedEntry:
    return PlacedEntry(
        entry_id=figure.entry_id,
        title=figure.title,
        gist=figure.gist,
        origin=figure.origin,
        existing=existing,
    )


def _check_network_item(
    scope: _Scope, access: Access, index: int, item: PlaceDefinition
) -> None:
    if is_file_bound(item.definition):
        msg = (
            f"Item {index} is file-bound; a network board draws network charts. "
            "Place input figures with run= on the run's board."
        )
        raise UnprocessableError(msg)
    render_chart_response(access.project, item.definition)
    if scope.scope_id not in item.definition.networks:
        msg = f"Item {index} does not draw the network {scope.scope_id!r}."
        raise UnprocessableError(msg)


def _check_run_item(
    scope: _Scope, access: Access, index: int, item: PlaceDefinition
) -> None:
    """A run board takes only file-bound figures whose files the project has."""
    if not is_file_bound(item.definition):
        msg = f"Item {index} is network-bound; a run board takes file-bound charts."
        raise UnprocessableError(msg)
    paths = bound_files(item.definition)
    for state in files.peek(scope.db, access.project, paths):
        if state.state == "missing":
            msg = f"Item {index}: the project has no file {state.path!r}."
            raise NotFoundError(msg)


def _check_map_item(
    scope: _Scope, access: Access, index: int, item: PlaceDefinition
) -> None:
    """A map board takes grid and geometry charts of project files.

    It also takes capacity maps of project networks.
    """
    definition = item.definition
    if isinstance(definition, CapacityMapChart):
        require_network(access.project, definition.networks[0])
        render_chart_response(access.project, definition)
        return
    if not is_file_bound(definition) or definition.source not in {"grid", "geometry"}:
        msg = (
            f"Item {index} is not a map layer; a map board takes only grid and "
            "geometry charts of input files and capacity maps, not tables or other "
            "network charts."
        )
        raise UnprocessableError(msg)
    _check_run_item(scope, access, index, item)


def _check_compare_item(access: Access, index: int, item: PlaceDefinition) -> None:
    """A compare board takes compare-source charts over solved records."""
    definition = item.definition
    if not isinstance(definition, CompareChart):
        msg = f"Item {index}: a Compare board takes compare-source definitions."
        raise UnprocessableError(msg)
    for network in definition.networks:
        record = require_network(access.project, network)
        if not record_profile(record).solved:
            msg = f"Item {index}: the network {network!r} is not solved."
            raise UnprocessableError(msg)
    render_chart_response(access.project, definition)


def _check_entry(scope: _Scope, index: int, item: PlaceEntry) -> None:
    """An entry item points at a slot or row `merge` resolves, else it is refused."""
    rows = scope.rows()
    figures, hidden = merge(scope.entries, rows)
    on_board = {f.entry_id for f in figures} | {h.slug for h in hidden}
    if item.entry in on_board:
        return
    skipped = next(
        (e for e in scope.entries if e.slug == item.entry and e.skipped), None
    )
    if skipped is not None:
        msg = (
            f"Item {index} points at {item.entry!r}, which this board "
            f"does not draw: {skipped.skipped}."
        )
        raise UnprocessableError(msg)
    msg = f"Item {index} points at {item.entry!r}, which is not on the board."
    raise NotFoundError(msg)


def _validate(scope: _Scope, access: Access, items: list[PlaceItem]) -> None:
    """Pass 1: refuse the whole batch on the first bad item, writing nothing."""
    known = set(scope.catalogue) | {str(r.id) for r in scope.rows() if r.slug is None}
    for index, item in enumerate(items):
        if isinstance(item, PlaceEntry):
            _check_entry(scope, index, item)
            continue
        if scope.kind == "map":
            _check_map_item(scope, access, index, item)
        elif scope.kind == "compare":
            _check_compare_item(access, index, item)
        elif scope.kind == "run":
            _check_run_item(scope, access, index, item)
        else:
            _check_network_item(scope, access, index, item)
        replace = item.replace
        if replace is not None and replace not in known:
            msg = f"Item {index} replaces {replace!r}, which is not on the board."
            raise NotFoundError(msg)


def _point_at(scope: _Scope, item: PlaceEntry) -> PlacedEntry:
    """Answer with the figure `item` points at, restoring it if it was hidden."""
    hide = next(
        (r for r in scope.rows() if r.slug == item.entry and r.definition is None),
        None,
    )
    if hide is not None:
        scope.db.delete(hide)
        scope.db.flush()
    return _placed(_figure(scope, item.entry), existing=True)


def _place_one(
    scope: _Scope,
    item: PlaceItem,
    message_id: uuid.UUID | None,
    *,
    origin: EntryOrigin,
    title: str | None,
) -> PlacedEntry:
    """Pass 2 for one item, against the board as the earlier items left it."""
    if isinstance(item, PlaceEntry):
        return _point_at(scope, item)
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
        row = scope.new_row(origin=origin, title=title, **fields)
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
        placed = [
            _place_one(scope, item, message_id, origin=EntryOrigin.ASKED, title=None)
            for item in items
        ]
    except Exception:
        db.rollback()
        raise
    db.commit()
    return placed


def add_entry(
    db: Session, access: Access, kind: ScopeKind, scope_id: str, item: AddEntry
) -> Board:
    """Add a figure the user chose, titled by them, then the new board."""
    require(access, ProjectRole.EDITOR)
    scope = _Scope(db, access, kind, scope_id)
    place = PlaceDefinition(definition=item.definition, caption=item.caption)
    try:
        _validate(scope, access, [place])
        _place_one(scope, place, None, origin=EntryOrigin.ADDED, title=item.title)
    except Exception:
        db.rollback()
        raise
    db.commit()
    return scope.board()


def reorder(
    db: Session,
    access: Access,
    kind: ScopeKind,
    scope_id: str,
    entry_ids: list[str],
) -> Board:
    """Store the appended entries in `entry_ids` order, then the new board."""
    require(access, ProjectRole.EDITOR)
    scope = _Scope(db, access, kind, scope_id)
    rows = {str(r.id): r for r in scope.rows()}
    figures, _ = merge(scope.entries, list(rows.values()))
    appended = {f.entry_id: rows[f.entry_id] for f in figures if f.slug is None}
    if len(entry_ids) != len(set(entry_ids)) or set(entry_ids) != set(appended):
        msg = "The order must list every appended entry on the board exactly once."
        raise UnprocessableError(msg)
    for position, entry_id in enumerate(entry_ids):
        appended[entry_id].position = position
    db.commit()
    return scope.board()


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
