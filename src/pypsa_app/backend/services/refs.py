"""Builders for inline reference directives like `:run{id="..."}`, distinct
from the block `::plot{...}` directives in `services/plots/service.py`, plus
`unresolved_entity_refs`, the db-backed resolver report.py's referee check
injects to tell a written reference from a dangling one.
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import select

from pypsa_app.backend.models import Network, Report, Run

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def run_ref(run_id: UUID) -> str:
    return f':run{{id="{run_id}"}}'


def network_ref(network_id: UUID) -> str:
    return f':network{{id="{network_id}"}}'


def report_ref(report_id: UUID) -> str:
    return f':report{{id="{report_id}"}}'


_MODELS: dict[str, type[Run | Network | Report]] = {
    "run": Run,
    "network": Network,
    "report": Report,
}


def unresolved_entity_refs(
    db: Session, project_id: UUID, refs: list[tuple[str, str]]
) -> set[tuple[str, str]]:
    """The (kind, id) pairs in refs naming no such row in this project.

    An id that fails `UUID(id)` is unresolved without a query. Otherwise one
    `select(Model.id).where(Model.id.in_(ids), Model.project_id ==
    project_id)` per kind. Anything the query doesn't return is unresolved.
    """
    by_kind: dict[str, set[str]] = defaultdict(set)
    for kind, entity_id in refs:
        by_kind[kind].add(entity_id)

    unresolved: set[tuple[str, str]] = set()
    for kind, ids in by_kind.items():
        model = _MODELS[kind]
        valid: dict[str, UUID] = {}
        for entity_id in ids:
            try:
                valid[entity_id] = UUID(entity_id)
            except ValueError:
                unresolved.add((kind, entity_id))
        if not valid:
            continue
        found = set(
            db.scalars(
                select(model.id).where(
                    model.id.in_(valid.values()), model.project_id == project_id
                )
            )
        )
        unresolved |= {
            (kind, entity_id) for entity_id, uid in valid.items() if uid not in found
        }
    return unresolved
