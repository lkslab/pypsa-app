"""A network's Results board: the charts drawn for one network, in order.

A board is the server-side list behind the network tab's Results section
(lkslab/pypsa-app#495). Entries come from the agent (asked, adjusted) or the
figure ranker (seeded, ranked); each is a chart definition with a title and a
gist, identified by the definition's fingerprint so the same chart is never on
a board twice. "Send to project report" lives in the reports domain
(`services/reports/board_send.py`), above this one.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import NetworkChart
from pypsa_app.backend.schemas.boards import BoardEntry
from pypsa_app.backend.schemas.charts import ChartDefinition
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.services.charts.directive import chart_directive
from pypsa_app.backend.services.charts.render import render_chart
from pypsa_app.backend.services.charts.spec import ChartRenderError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from uuid import UUID

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.boards import ChartOrigin, LedgerRow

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
    replace_entry_id: UUID | None = None,
) -> BoardItem:
    """A board item for `row`, with `query` merged over the plot's parameters.

    The source, form, networks and facet stay the catalogue's: parameters are
    the only handle. The chart is rendered once here, so an unavailable row or
    a bad override refuses (422) before anything is written, and the render
    cache is warm when the board is read.
    """
    if row.definition is None:
        msg = f"{row.plot.name} does not apply to {row.network.name}: {row.reason}"
        raise ChartRenderError(msg)
    definition = row.definition
    adjusted = bool(query)
    if query:
        definition = parse_definition(
            definition.source,
            definition.form,
            {**definition.query, **query},
            definition.networks,
            definition.facet,
        )
    render_chart(project, definition)
    title = f"{row.plot.name} — {row.network.name}"
    if adjusted:
        title += ", adjusted"
    return BoardItem(row, definition, title, row.plot.role, replace_entry_id)


def list_board(db: Session, project: Project, path: str) -> list[NetworkChart]:
    """The network's board, top first."""
    return list(
        db.scalars(
            select(NetworkChart)
            .where(
                NetworkChart.project_id == project.id,
                NetworkChart.network_path == path,
            )
            .order_by(NetworkChart.position, NetworkChart.created_at)
        )
    )


def board_fingerprints(db: Session, project: Project, path: str) -> set[str]:
    """The fingerprints on the network's board."""
    return {e.fingerprint for e in list_board(db, project, path)}


def board_slugs(
    db: Session, project: Project, path: str, record_version: str
) -> tuple[set[str], set[str]]:
    """The catalogue slugs on the board drawn at `record_version`, and those
    drawn against an older version (the ranker's novelty reads both)."""
    current: set[str] = set()
    older: set[str] = set()
    for entry in list_board(db, project, path):
        if entry.slug is None:
            continue
        drawn_now = entry.record_version_drawn == record_version
        (current if drawn_now else older).add(entry.slug)
    return current, older


def entry_definition(entry: NetworkChart) -> ChartDefinition:
    """The chart definition an entry draws."""
    return ChartDefinition.model_validate(entry.definition)


def get_entry(db: Session, project: Project, entry_id: UUID) -> NetworkChart:
    """The board entry `entry_id` of this project, or `BoardEntryNotFoundError`."""
    entry = db.get(NetworkChart, entry_id)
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
) -> list[NetworkChart]:
    """Put `items` on their networks' boards and commit, one row per item.

    A chart already on the board (same fingerprint) is returned as it is, its
    drawn version refreshed, never duplicated. An item that replaces an entry
    takes that entry's position and the old row goes. Anything else goes to
    the bottom. Two writers racing on the same chart are settled by the
    unique index: the loser reads the winner's row.
    """
    rows: list[NetworkChart] = []
    for item in items:
        path = item.row.network.path
        rows.append(_add_entry(db, project, path, item, origin, message_id))
    db.commit()
    for row in rows:
        db.refresh(row)
    return rows


def _add_entry(
    db: Session,
    project: Project,
    path: str,
    item: BoardItem,
    origin: ChartOrigin,
    message_id: UUID | None,
) -> NetworkChart:
    fp = fingerprint(item.definition)
    existing = _find(db, project, path, fp)
    if existing is not None:
        existing.record_version_drawn = item.row.record_version
        return existing
    if item.replace_entry_id is not None:
        old = get_entry(db, project, item.replace_entry_id)
        if old.network_path != path:
            raise BoardEntryNotFoundError
        position = old.position
        db.delete(old)
        db.flush()
    else:
        position = _next_position(db, project, path)
    row = NetworkChart(
        project_id=project.id,
        network_path=path,
        position=position,
        definition=item.definition.model_dump(mode="json"),
        fingerprint=fp,
        slug=item.slug,
        title=item.title,
        gist=item.gist,
        origin=origin,
        message_id=message_id,
        record_version_drawn=item.row.record_version,
    )
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError:
        won = _find(db, project, path, fp)
        if won is None:  # pragma: no cover - the index refused for another reason
            raise
        return won
    return row


def _find(db: Session, project: Project, path: str, fp: str) -> NetworkChart | None:
    return db.scalar(
        select(NetworkChart).where(
            NetworkChart.project_id == project.id,
            NetworkChart.network_path == path,
            NetworkChart.fingerprint == fp,
        )
    )


def _next_position(db: Session, project: Project, path: str) -> int:
    top = db.scalar(
        select(func.max(NetworkChart.position)).where(
            NetworkChart.project_id == project.id,
            NetworkChart.network_path == path,
        )
    )
    return 0 if top is None else top + 1


def remove_entry(db: Session, entry: NetworkChart) -> None:
    """Take the entry off its board."""
    db.delete(entry)
    db.commit()


def board_response(entry: NetworkChart) -> BoardEntry:
    """The entry as the API hands it out, with its directive."""
    definition = entry_definition(entry)
    return BoardEntry(
        id=entry.id,
        project_id=entry.project_id,
        network_path=entry.network_path,
        position=entry.position,
        definition=definition,
        fingerprint=entry.fingerprint,
        slug=entry.slug,
        title=entry.title,
        gist=entry.gist,
        origin=cast("ChartOrigin", entry.origin),
        message_id=entry.message_id,
        record_version_drawn=entry.record_version_drawn,
        sent_to_report_at=entry.sent_to_report_at,
        created_at=entry.created_at,
        directive=chart_directive(definition, frame={"title": entry.title}),
    )
