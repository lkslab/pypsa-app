"""Boards: the charts drawn for one scope, in order.

A board is the server-side list behind a network tab's Results section and a
run's (or planned run's) Inputs section (lkslab/pypsa-app#495, #496). Entries
come from the agent (asked, adjusted) or the figure ranker (seeded, ranked);
each is a chart definition with a title and a gist, identified by the
definition's fingerprint so the same chart is never on a board twice. A
planned run's board moves to the run its study submits (`rescope`). "Send to
project report" lives in the reports domain (`services/reports/
board_send.py`), above this one.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import BoardChart
from pypsa_app.backend.schemas.boards import BoardEntry, BoardScope
from pypsa_app.backend.schemas.charts import ChartDefinition
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.directive import chart_directive
from pypsa_app.backend.services.charts.render import render_chart
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.charts.titles import default_title

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence
    from uuid import UUID

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.boards import ChartOrigin, LedgerRow, ScopeKind

__all__ = [
    "BoardEntryNotFoundError",
    "BoardItem",
    "add_entries",
    "board_fingerprints",
    "board_response",
    "board_slugs",
    "entry_definition",
    "fingerprint",
    "get_entry",
    "item_from_row",
    "list_board",
    "remove_entry",
    "remove_scope",
    "rescope",
    "scope_of",
]


class BoardEntryNotFoundError(NotFoundError):
    """No board entry has the given id in this project."""

    def __init__(self) -> None:
        super().__init__("Board entry not found")


def fingerprint(definition: ChartDefinition) -> str:
    """The sha256 of the definition's canonical JSON: the identity of a chart."""
    canonical = json.dumps(
        definition.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


@dataclass(frozen=True)
class BoardItem:
    """One chart to put on a board: the ledger row it came from, the
    definition to draw (the row's, or the row's with changed parameters), its
    title and gist, and the entry it replaces when it is an adjustment."""

    row: LedgerRow
    definition: ChartDefinition
    title: str
    gist: str
    replace_entry_id: UUID | None = None

    @property
    def slug(self) -> str:
        return self.row.plot.slug


def item_from_row(
    project: Project,
    row: LedgerRow,
    *,
    query: Mapping[str, Any] | None = None,
    networks: Sequence[str] | None = None,
    replace_entry_id: UUID | None = None,
) -> BoardItem:
    """A board item for `row`, with `query` merged over the plot's parameters.

    The source, form and facet stay the catalogue's: parameters are the only
    handle, and for a comparison the networks it sets side by side. The
    chart is rendered once here, so an unavailable row or a bad override
    refuses (422) before anything is written, and the render cache is warm
    when the board is read.
    """
    if row.definition is None:
        msg = f"{row.plot.name} does not apply to {row.scope.name}: {row.reason}"
        raise ChartRenderError(msg)
    definition = row.definition
    if networks is not None and definition.source != "compare":
        msg = "networks: only a comparison row takes other networks"
        raise ChartRenderError(msg)
    adjusted = bool(query) or networks is not None
    if adjusted:
        definition = parse_definition(
            definition.source,
            definition.form,
            {**definition.query, **(query or {})},
            list(networks) if networks is not None else definition.networks,
            definition.facet,
        )
    render_chart(project, definition)
    return BoardItem(
        row,
        definition,
        _title(row, definition, adjusted=adjusted),
        row.plot.role,
        replace_entry_id,
    )


def _title(row: LedgerRow, definition: ChartDefinition, *, adjusted: bool) -> str:
    """`"Technology costs — Planned run"`; an adjustment that changes what the
    chart shows (its family, its layer) names it, `"Technology costs: Industrial
    steam, 100-200 °C — Planned run"`, one that only tunes it reads ", adjusted"."""
    if adjusted and row.definition is not None:
        chosen = default_title(definition)
        if chosen != default_title(row.definition):
            return f"{chosen} — {row.scope.name}"
    title = f"{row.plot.name} — {row.scope.name}"
    return title + (", adjusted" if adjusted else "")


def scope_of(entry: BoardChart) -> BoardScope:
    """The scope an entry's board belongs to."""
    return BoardScope.model_validate({"kind": entry.scope_kind, "id": entry.scope_id})


def _in_scope(project: Project, scope: BoardScope) -> list[Any]:
    return [
        BoardChart.project_id == project.id,
        BoardChart.scope_kind == scope.kind,
        BoardChart.scope_id == scope.id,
    ]


def list_board(db: Session, project: Project, scope: BoardScope) -> list[BoardChart]:
    """The scope's board, top first."""
    return list(
        db.scalars(
            select(BoardChart)
            .where(*_in_scope(project, scope))
            .order_by(BoardChart.position, BoardChart.created_at)
        )
    )


def board_fingerprints(db: Session, project: Project, scope: BoardScope) -> set[str]:
    """The fingerprints on the scope's board."""
    return {e.fingerprint for e in list_board(db, project, scope)}


def board_slugs(
    db: Session, project: Project, scope: BoardScope, version: str
) -> tuple[set[str], set[str]]:
    """The catalogue slugs on the board drawn at `version`, and those drawn
    against another (the ranker's novelty reads both)."""
    current: set[str] = set()
    older: set[str] = set()
    for entry in list_board(db, project, scope):
        if entry.slug is None:
            continue
        drawn_now = entry.version_drawn == version
        (current if drawn_now else older).add(entry.slug)
    return current, older


def entry_definition(entry: BoardChart) -> ChartDefinition:
    """The chart definition an entry draws."""
    return ChartDefinition.model_validate(entry.definition)


def get_entry(db: Session, project: Project, entry_id: UUID) -> BoardChart:
    """The board entry `entry_id` of this project, or `BoardEntryNotFoundError`."""
    entry = db.get(BoardChart, entry_id)
    if entry is None or entry.project_id != project.id:
        raise BoardEntryNotFoundError
    return entry


def add_entries(
    db: Session,
    project: Project,
    items: Sequence[BoardItem],
    *,
    origin: ChartOrigin,
    message_id: UUID | None,
) -> list[BoardChart]:
    """Put `items` on their scopes' boards and commit, one row per item.

    A chart already on the board (same fingerprint) is returned as it is, its
    drawn version refreshed, never duplicated. An item that replaces an entry
    takes that entry's position and the old row goes. Anything else goes to
    the bottom. Two writers racing on the same chart are settled by the
    unique index: the loser reads the winner's row.
    """
    rows: list[BoardChart] = []
    for item in items:
        scope = BoardScope(kind=item.row.scope.kind, id=item.row.scope.id)
        rows.append(_add_entry(db, project, scope, item, origin, message_id))
    db.commit()
    for row in rows:
        db.refresh(row)
    return rows


def _add_entry(
    db: Session,
    project: Project,
    scope: BoardScope,
    item: BoardItem,
    origin: ChartOrigin,
    message_id: UUID | None,
) -> BoardChart:
    fp = fingerprint(item.definition)
    existing = _find(db, project, scope, fp)
    if existing is not None:
        existing.version_drawn = item.row.version
        return existing
    if item.replace_entry_id is not None:
        old = get_entry(db, project, item.replace_entry_id)
        if scope_of(old) != scope:
            raise BoardEntryNotFoundError
        position = old.position
        db.delete(old)
        db.flush()
    else:
        position = _next_position(db, project, scope)
    row = BoardChart(
        project_id=project.id,
        scope_kind=scope.kind,
        scope_id=scope.id,
        position=position,
        definition=item.definition.model_dump(mode="json"),
        fingerprint=fp,
        slug=item.slug,
        title=item.title,
        gist=item.gist,
        origin=origin,
        message_id=message_id,
        version_drawn=item.row.version,
    )
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError:
        won = _find(db, project, scope, fp)
        if won is None:  # pragma: no cover - the index refused for another reason
            raise
        return won
    return row


def _find(
    db: Session, project: Project, scope: BoardScope, fp: str
) -> BoardChart | None:
    return db.scalar(
        select(BoardChart).where(
            *_in_scope(project, scope), BoardChart.fingerprint == fp
        )
    )


def _next_position(db: Session, project: Project, scope: BoardScope) -> int:
    top = db.scalar(
        select(func.max(BoardChart.position)).where(*_in_scope(project, scope))
    )
    return 0 if top is None else top + 1


def remove_entry(db: Session, entry: BoardChart) -> None:
    """Take the entry off its board."""
    db.delete(entry)
    db.commit()


def remove_scope(db: Session, project: Project, scope: BoardScope) -> int:
    """Drop a scope's whole board (its run or session went), without
    committing; returns how many entries went."""
    entries = list_board(db, project, scope)
    for entry in entries:
        db.delete(entry)
    return len(entries)


def rescope(
    db: Session,
    project: Project,
    source: BoardScope,
    target: BoardScope,
    rewrite: Callable[[ChartDefinition], ChartDefinition] | None = None,
    retitle: Callable[[str], str] | None = None,
) -> list[BoardChart]:
    """Move `source`'s board under `target`, positions after `target`'s own,
    each definition passed through `rewrite` (a planned run's maps re-framed
    on the run's countries) and its fingerprint recomputed, each title through
    `retitle`. An entry whose chart `target` already holds goes. Does not
    commit."""
    moved: list[BoardChart] = []
    position = _next_position(db, project, target)
    taken = board_fingerprints(db, project, target)
    for entry in list_board(db, project, source):
        definition = entry_definition(entry)
        if rewrite is not None:
            definition = rewrite(definition)
        fp = fingerprint(definition)
        if fp in taken:
            db.delete(entry)
            continue
        entry.scope_kind = target.kind
        entry.scope_id = target.id
        entry.definition = definition.model_dump(mode="json")
        entry.fingerprint = fp
        if retitle is not None:
            entry.title = retitle(entry.title)[:255]
        entry.position = position
        position += 1
        taken.add(fp)
        moved.append(entry)
    db.flush()
    return moved


def board_response(entry: BoardChart) -> BoardEntry:
    """The entry as the API hands it out, with its directive."""
    definition = entry_definition(entry)
    return BoardEntry(
        id=entry.id,
        project_id=entry.project_id,
        scope_kind=cast("ScopeKind", entry.scope_kind),
        scope_id=entry.scope_id,
        position=entry.position,
        definition=definition,
        fingerprint=entry.fingerprint,
        slug=entry.slug,
        title=entry.title,
        gist=entry.gist,
        origin=cast("ChartOrigin", entry.origin),
        message_id=entry.message_id,
        version_drawn=entry.version_drawn,
        sent_to_report_at=entry.sent_to_report_at,
        created_at=entry.created_at,
        directive=chart_directive(definition, frame={"title": entry.title}),
    )
