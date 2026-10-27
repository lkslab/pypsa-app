"""The figure decisions of one session, read back for the Figure ranking tab.

`write_decision` logs every candidate's value with the gate's cost and the
constants in effect; this module turns those rows into what the tab plots:
each candidate's value per decision against the bars it had to clear. The
bars come from the row's own constants through `gate`'s helpers, so a
decision made before a refit reads as it was gated.
"""

from __future__ import annotations

import dataclasses
from typing import TYPE_CHECKING, Any, Final, cast

from sqlalchemy import select

from pypsa_app.backend.models import FigureDecision
from pypsa_app.backend.schemas.agent import (
    FigureCandidateTrace,
    FigureDecisionTrace,
)
from pypsa_app.backend.services.agent.figures.gate import (
    DEFAULT_CONSTANTS,
    TOP_LEVEL,
    GateConstants,
    Mode,
    margin,
)
from pypsa_app.backend.services.charts.catalogue import PLOTS
from pypsa_app.backend.services.charts.comparisons import COMPARE_PLOTS
from pypsa_app.backend.services.charts.inputs.catalogue import INPUT_PLOTS

if TYPE_CHECKING:
    from collections.abc import Mapping
    from uuid import UUID

    from sqlalchemy.orm import Session

_NAMES: Final[dict[str, str]] = {
    **{p.slug: p.name for p in PLOTS},
    **{p.slug: p.name for p in INPUT_PLOTS},
    **{p.slug: p.name for p in COMPARE_PLOTS},
}
_FIELDS: Final = {f.name for f in dataclasses.fields(GateConstants)}


def constants_of(stored: Mapping[str, Any] | None) -> GateConstants:
    """The constants a row was gated with; keys it lacks take the defaults."""
    known = {k: v for k, v in (stored or {}).items() if k in _FIELDS}
    return dataclasses.replace(DEFAULT_CONSTANTS, **known)


def _label(slug: str, scope_kind: str, scope_id: str) -> str:
    name = _NAMES.get(slug, slug)
    if scope_kind == "network":
        scope = scope_id.rstrip("/").rsplit("/", 1)[-1].removesuffix(".record")
    else:
        scope = f"{scope_kind} {scope_id[:8]}"
    return f"{name} ({scope})"


def _float(value: Any) -> float | None:
    return float(value) if isinstance(value, int | float) else None


def decision_trace(index: int, row: FigureDecision) -> FigureDecisionTrace:
    """One logged decision with each candidate's bar and tier."""
    gate: dict[str, Any] = dict(row.gate or {})
    constants = constants_of(gate.get("constants"))
    mode = cast("Mode", row.mode)
    cost = _float(gate.get("cost"))
    fired = {str(f.get("row_id")): f for f in row.fired or [] if isinstance(f, dict)}
    dumps = [c for c in row.candidates or [] if isinstance(c, dict)]
    ranked = sorted(dumps, key=lambda c: (-float(c["value"]), str(c["alias"])))
    candidates: list[FigureCandidateTrace] = []
    for rank, dump in enumerate(ranked, start=1):
        entropy = float(dump.get("entropy") or 0.0)
        bar = (
            cost + rank * constants.delta(mode) + margin(entropy, constants)
            if cost is not None and rank <= constants.k(mode)
            else None
        )
        hit = fired.get(str(dump["row_id"]))
        candidates.append(
            FigureCandidateTrace(
                row_id=str(dump["row_id"]),
                alias=str(dump["alias"]),
                slug=str(dump["slug"]),
                label=_label(
                    str(dump["slug"]),
                    str(dump.get("scope_kind", "network")),
                    str(dump.get("scope_id", "")),
                ),
                family=str(dump.get("family", "results")),
                rank=rank,
                value=float(dump["value"]),
                relevance=float(dump.get("expected") or 0.0) / TOP_LEVEL,
                p_none=float(dump.get("p_none") or 0.0),
                prior=float(dump.get("prior") or 0.0),
                novelty=float(dump.get("novelty") or 0.0),
                stage_fit=float(dump.get("stage_fit") or 0.0),
                inputs_open=float(dump.get("inputs_open") or 0.0),
                entropy=entropy,
                bar=bar,
                tier=hit.get("tier") if hit else None,
                entry_id=str(hit["entry_id"]) if hit else None,
            )
        )
    return FigureDecisionTrace(
        id=row.id,
        index=index,
        created_at=row.created_at,
        message_id=row.message_id,
        mode=mode,
        provider=row.provider,
        stage=gate.get("stage"),
        skipped=gate.get("skipped"),
        cost=cost,
        terms={k: float(v) for k, v in (gate.get("terms") or {}).items()},
        fire_bar=(
            cost + constants.delta(mode) + constants.margin_floor
            if cost is not None
            else None
        ),
        ref_bar=cost + constants.tau_ref if cost is not None else None,
        k=constants.k(mode),
        model_cost=row.cost,
        candidates=candidates,
    )


def session_trace(db: Session, session_id: UUID) -> list[FigureDecisionTrace]:
    """The session's decisions, oldest first, numbered from 1."""
    rows = db.scalars(
        select(FigureDecision)
        .where(FigureDecision.session_id == session_id)
        .order_by(FigureDecision.created_at, FigureDecision.id)
    )
    return [decision_trace(i, row) for i, row in enumerate(rows, start=1)]


__all__ = ["constants_of", "decision_trace", "session_trace"]
