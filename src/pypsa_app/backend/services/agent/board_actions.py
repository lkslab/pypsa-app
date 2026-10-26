"""The agent's board actions: put ledger rows on their boards.

`show_plots_action` is what the `show_plots` tool runs through `calls`:
every item names a ledger row (a network's results plot, or a study's input
plot on its planned run or run), optionally with changed parameters and the
entry it adjusts (lkslab/pypsa-app#495, #496).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.policy import require
from pypsa_app.backend.schemas.boards import ShownEntry, ShowPlotsResult
from pypsa_app.backend.services.agent.planned_run import resolve_any_row
from pypsa_app.backend.services.charts.board import (
    BoardItem,
    add_entries,
    item_from_row,
    scope_of,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from sqlalchemy.orm import Session

    from pypsa_app.backend.policy import Access
    from pypsa_app.backend.schemas.boards import ChartOrigin, ShowPlotItem

__all__ = ["show_plots_action"]


def show_plots_action(
    db: Session,
    access: Access,
    items: Sequence[ShowPlotItem],
    *,
    message_id: UUID | None,
) -> ShowPlotsResult:
    """Put each item's plot on its scope's board, in the order given.

    Every row is resolved and rendered before anything is written, so an
    unknown row id (404) or an unavailable plot or bad override (422)
    refuses the whole call. An item with overrides or a replaced entry is an
    adjustment; the rest are asked for.
    """
    require(access, ProjectRole.EDITOR)
    project = access.project
    prepared: list[tuple[BoardItem, ChartOrigin]] = [
        (
            item_from_row(
                project,
                resolve_any_row(db, project, item.row_id),
                query=item.query,
                networks=item.networks,
                replace_entry_id=item.replace_entry_id,
            ),
            "adjusted"
            if item.query or item.networks or item.replace_entry_id
            else "asked",
        )
        for item in items
    ]
    shown: list[ShownEntry] = []
    for board_item, origin in prepared:
        (entry,) = add_entries(
            db, project, [board_item], origin=origin, message_id=message_id
        )
        shown.append(
            ShownEntry(
                entry_id=entry.id,
                scope_kind=scope_of(entry).kind,
                scope_id=entry.scope_id,
                slug=entry.slug,
                title=entry.title,
                gist=entry.gist,
            )
        )
    return ShowPlotsResult(project_id=project.id, entries=shown)
