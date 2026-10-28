"""A ledger row as the ranker's candidate input: the one place the ranker's
pure core meets the ledger's row type (`read_plan_inputs` and the replay
harness both convert through it)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.services.agent.figures.candidates import CandidateInput
from pypsa_app.backend.services.charts.board import fingerprint

if TYPE_CHECKING:
    from pypsa_app.backend.schemas.boards import LedgerRow

__all__ = ["candidate_input"]


def candidate_input(row: LedgerRow) -> CandidateInput:
    """`row` flattened for `build_candidates`: a results row is drawable when
    its record is solved and the plot applies, an input row when its dataset
    is in the store."""
    network = row.network
    return CandidateInput(
        row_id=row.row_id,
        slug=row.plot.slug,
        name=row.plot.name,
        scope_id=row.scope.id,
        scope_name=row.scope.name,
        run_id=str(network.run_id) if network and network.run_id else None,
        solved=row.available and (network.solved if network else True),
        role=row.plot.role,
        fingerprint=fingerprint(row.definition) if row.definition else None,
        version=row.version,
        family=row.plot.family,
        scope_kind=row.scope.kind,
        definition=row.definition,
    )
