"""The database reader of the ranker: everything a decision needs, read once
into plain values for the pure core (lkslab/pypsa-app#495).

`read_plan_inputs` gathers the project's ledger rows as candidate inputs,
the boards' fingerprints and slugs, the session's stage, specs and topic
card, the landing lines, the recent turns and the session's decision history.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from pypsa_app.backend.models import AgentMessage
from pypsa_app.backend.referee.specs import settled_entries
from pypsa_app.backend.services.agent.artifacts import SPECS, peek_session_artifact
from pypsa_app.backend.services.agent.figures.candidates import CandidateInput
from pypsa_app.backend.services.agent.figures.digest import (
    MESSAGE_BUDGET,
    TURNS_KEPT,
    BoardLine,
    Turn,
)
from pypsa_app.backend.services.agent.figures.log import History, session_history
from pypsa_app.backend.services.agent.landing import project_networks
from pypsa_app.backend.services.agent.session import parts_text
from pypsa_app.backend.services.agent.stage import study_stage
from pypsa_app.backend.services.charts.board import (
    board_slugs,
    fingerprint,
    list_board,
)
from pypsa_app.backend.services.charts.ledger import project_ledger
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.boards import LedgerRow
    from pypsa_app.backend.schemas.turn import Stage

logger = logging.getLogger(__name__)

__all__ = ["PlanInputs", "read_plan_inputs", "topic_plot_ids"]


@dataclass(frozen=True)
class PlanInputs:
    """What one decision reads off the database, as plain values."""

    rows: dict[str, LedgerRow]
    """Every ledger row by id, so a fired candidate finds its definition."""
    inputs: list[CandidateInput]
    board_fingerprints: set[str]
    board_slugs_older: set[str]
    stage: Stage
    specs_text: str | None
    topic: str | None
    topic_plot_ids: list[str]
    landing: list[str] = field(default_factory=list)
    board: list[BoardLine] = field(default_factory=list)
    turns: list[Turn] = field(default_factory=list)
    history: History = field(default_factory=lambda: History(0, None, 0, ()))


def topic_plot_ids(topic: str | None) -> list[str]:
    """The `plots[].id` of the topic card `topic`, the first model section that
    lists any; empty for no topic or an unreadable card."""
    if not topic:
        return []
    try:
        from agent_contract import knowledge  # noqa: PLC0415 - optional read

        card = knowledge.load_topic(settings.knowledge_path, topic)
    except Exception:  # noqa: BLE001 - a prior, not a refusal
        logger.debug("topic card %s not readable for the ranker", topic)
        return []
    for model in ("pypsa-eur", "pypsa-earth"):
        ids = _section_plot_ids(card, model)
        if ids:
            return ids
    return []


def _section_plot_ids(card: Any, model: str) -> list[str]:
    try:
        plots = card.section(model).plots
    except Exception:  # noqa: BLE001 - no section for that model
        return []
    return [str(p["id"]) for p in plots if isinstance(p, dict) and "id" in p]


def _candidate_input(row: LedgerRow) -> CandidateInput:
    return CandidateInput(
        row_id=row.row_id,
        slug=row.plot.slug,
        name=row.plot.name,
        network_path=row.network.path,
        network_name=row.network.name,
        run_id=str(row.network.run_id) if row.network.run_id else None,
        solved=row.available and row.network.solved,
        role=row.plot.role,
        fingerprint=fingerprint(row.definition) if row.definition else None,
        record_version=row.record_version,
    )


def _landing_lines(db: Session, project: Project) -> list[str]:
    lines: list[str] = []
    for info in project_networks(project, db=db):
        facts = [
            "solved" if info["solved"] else "not solved",
            f"from run {info['run_id']}" if info["run_id"] else "brought in",
        ]
        if info["bus_carriers"]:
            facts.append("carriers: " + ", ".join(info["bus_carriers"]))
        if info["countries"]:
            facts.append("countries: " + ", ".join(info["countries"]))
        lines.append(
            f"{info['name'] or 'unnamed'} ({info['path']}): " + "; ".join(facts)
        )
    return lines


def _turns(db: Session, session_id: UUID) -> list[Turn]:
    messages = db.scalars(
        select(AgentMessage)
        .where(
            AgentMessage.session_id == session_id,
            AgentMessage.active.is_(True),
            AgentMessage.role.in_(("user", "assistant")),
        )
        .order_by(AgentMessage.created_at.desc())
        .limit(2 * TURNS_KEPT)
    ).all()
    turns = [
        Turn(role=m.role, text=text[:MESSAGE_BUDGET])
        for m in reversed(messages)
        if (text := parts_text(m.parts))
    ]
    return turns[-TURNS_KEPT:]


def read_plan_inputs(
    db: Session,
    project: Project,
    *,
    session_id: UUID | None,
    networks: Sequence[str] | None,
) -> PlanInputs:
    """Read what a decision needs. `networks` narrows the boards read to
    those paths; None reads every ready network's."""
    rows = project_ledger(project)
    by_id = {row.row_id: row for row in rows}
    paths = sorted({row.network.path for row in rows})
    if networks is not None:
        paths = [p for p in paths if p in set(networks)]
    fingerprints: set[str] = set()
    older: set[str] = set()
    board_lines: list[BoardLine] = []
    version_of = {row.network.path: row.record_version for row in rows}
    names = {row.network.path: row.network.name for row in rows}
    for path in paths:
        for entry in list_board(db, project, path):
            fingerprints.add(entry.fingerprint)
            board_lines.append(
                BoardLine(
                    title=entry.title,
                    network_name=names.get(path, path),
                    origin=entry.origin,
                )
            )
        _, old = board_slugs(db, project, path, version_of[path])
        older |= old
    specs_text: str | None = None
    stage: Stage = "scoping"
    history = History(0, None, 0, ())
    turns: list[Turn] = []
    if session_id is not None:
        specs_text = peek_session_artifact(project, session_id, SPECS)
        stage = study_stage(db, project, session_id)
        history = session_history(db, session_id)
        turns = _turns(db, session_id)
    elif any(row.network.run_id for row in rows if row.network.path in set(paths)):
        stage = "post-oracle"
    settled: dict[str, Any] = settled_entries(specs_text) if specs_text else {}
    topic = settled.get("topic_card")
    topic = str(topic) if isinstance(topic, str) and topic else None
    return PlanInputs(
        rows=by_id,
        inputs=[_candidate_input(row) for row in rows],
        board_fingerprints=fingerprints,
        board_slugs_older=older,
        stage=stage,
        specs_text=specs_text,
        topic=topic,
        topic_plot_ids=topic_plot_ids(topic),
        landing=_landing_lines(db, project),
        board=board_lines,
        turns=turns,
        history=history,
    )
