"""A run's first Compare board: a fixed set of comparisons, no ranker.

When a run has two or more solved scenario networks, its Compare board gets
the comparisons a reader asks first: what each scenario costs and where,
what it emits, how its energy balances or its electricity is made, what its
energy costs, and the scorecard. The set is fixed (`SEEDED`), a plot that
does not apply is left out, and seeding again after another scenario lands
replaces the seeded entries with the wider comparison instead of adding a
second copy; an entry the agent or the reader asked for is never touched.
"""

from __future__ import annotations

import hashlib
import logging
from typing import TYPE_CHECKING, Final

from sqlalchemy import select

from pypsa_app.backend.models import Run, Task
from pypsa_app.backend.services.agent.planned_run import (
    compare_members,
    run_compare_scope,
    run_scope,
)
from pypsa_app.backend.services.charts.board import (
    BoardItem,
    add_entries,
    item_from_row,
    list_board,
)
from pypsa_app.backend.services.charts.ledger import compare_ledger
from pypsa_app.backend.services.tasks.queue import enqueue_task

if TYPE_CHECKING:
    from uuid import UUID

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import BoardChart, Project
    from pypsa_app.backend.schemas.boards import LedgerRow

logger = logging.getLogger(__name__)

__all__ = ["SEEDED", "compare_seed_key", "queue_compare_seed", "seed_comparisons"]

# The comparisons a run's Compare board opens with, in board order; the
# balance by sector stands in for the generation mix on a sector-coupled run.
SEEDED: Final = (
    "c17-scorecard",
    "c01-total-system-cost",
    "c02-system-cost-by-sector",
    "c04-emissions-by-sector",
    "c10-energy-balance-by-sector",
    "c13-mean-prices",
)
_FALLBACK: Final = {"c10-energy-balance-by-sector": "c11-electricity-generation-mix"}


def compare_seed_key(project_id: object, run_id: object, version: str) -> str:
    """A fixed-length idempotency key, within `Task.idempotency_key`'s column."""
    digest = hashlib.sha256(f"{project_id}:{run_id}:{version}".encode()).hexdigest()
    return f"compare-seed:{digest}"


def _chosen(rows: list[LedgerRow]) -> list[LedgerRow]:
    by_slug = {row.plot.slug: row for row in rows}
    chosen: list[LedgerRow] = []
    for slug in SEEDED:
        row = by_slug.get(slug)
        if (row is None or not row.available) and slug in _FALLBACK:
            row = by_slug.get(_FALLBACK[slug])
        if row is not None and row.available:
            chosen.append(row)
    return chosen


def seed_comparisons(db: Session, project: Project, run_id: UUID) -> list[BoardChart]:
    """Put the fixed comparisons of run `run_id` on its Compare board; the
    entries a former seeding put there for the same plot are replaced."""
    run = db.get(Run, run_id)
    if run is None or run.project_id != project.id:
        return []
    members = compare_members(db, project, run)
    if len(members) < 2:  # noqa: PLR2004 a comparison is of two or more
        return []
    scope = run_compare_scope(run)
    rows = _chosen(compare_ledger(project, scope, members))
    seeded = {
        entry.slug: entry
        for entry in list_board(db, project, scope)
        if entry.origin == "seeded" and entry.slug is not None
    }
    items: list[BoardItem] = []
    for row in rows:
        old = seeded.get(row.plot.slug)
        try:
            items.append(
                item_from_row(
                    project, row, replace_entry_id=None if old is None else old.id
                )
            )
        except Exception:  # noqa: BLE001 - one comparison that fails never stops the rest
            logger.warning("comparison %s on run %s failed", row.row_id, run_id)
    if not items:
        return []
    return add_entries(db, project, items, origin="seeded", message_id=None)


def queue_compare_seed(
    db: Session, project: Project, run: Run, version: str
) -> Task | None:
    """Queue the seeding of `run`'s Compare board for the members at
    `version` (a digest of their record paths and versions), once."""
    key = compare_seed_key(project.id, run.id, version)
    if db.scalar(select(Task).where(Task.idempotency_key == key)) is not None:
        return None
    return enqueue_task(
        db,
        kind="seed_comparisons",
        project=project,
        payload={"project_id": str(project.id), "run_id": str(run.id)},
        label=f"Seed the Compare board of {run_scope(run).name}",
        idempotency_key=key,
        group_key=f"annotate:{project.id}",
    )
