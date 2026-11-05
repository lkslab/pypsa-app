"""The database reader of the ranker: everything a decision needs, read once
into plain values for the pure core (lkslab/pypsa-app#495).

`read_plan_inputs` gathers the project's ledger rows as candidate inputs
(every ready network's results plots, and the input plots of the session's
study scope, lkslab/pypsa-app#496), the boards' fingerprints and slugs, the
session's stage, specs and topic card, the landing lines, the recent turns
and the session's decision history.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from pypsa_app.backend.models import AgentMessage, Run
from pypsa_app.backend.referee.specs import settled_entries
from pypsa_app.backend.services.agent.artifacts import SPECS, peek_session_artifact
from pypsa_app.backend.services.agent.figures.candidates import TopicPin
from pypsa_app.backend.services.agent.figures.digest import (
    MESSAGE_BUDGET,
    TURNS_KEPT,
    BoardLine,
    Turn,
)
from pypsa_app.backend.services.agent.figures.log import History, session_history
from pypsa_app.backend.services.agent.figures.rows import candidate_input
from pypsa_app.backend.services.agent.landing import project_networks
from pypsa_app.backend.services.agent.planned_run import (
    queue_missing_inputs,
    session_scope,
)
from pypsa_app.backend.services.agent.session import parts_text
from pypsa_app.backend.services.agent.stage import study_stage
from pypsa_app.backend.services.charts.board import (
    board_slugs,
    list_board,
)
from pypsa_app.backend.services.charts.ledger import input_ledger, project_ledger
from pypsa_app.backend.services.datasets.queue import fetching_versions
from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from datetime import datetime
    from uuid import UUID

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.boards import BoardScope, LedgerRow, LedgerScope
    from pypsa_app.backend.schemas.turn import Stage
    from pypsa_app.backend.services.agent.figures.candidates import CandidateInput

logger = logging.getLogger(__name__)

__all__ = ["PlanInputs", "newest_run_first", "read_plan_inputs", "topic_plot_ids"]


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
    topic_plot_ids: list[str | TopicPin]
    study_scope: LedgerScope | None = None
    """The session's Inputs scope (planned run or run), None outside a study."""
    landing: list[str] = field(default_factory=list)
    board: list[BoardLine] = field(default_factory=list)
    turns: list[Turn] = field(default_factory=list)
    history: History = field(default_factory=lambda: History(0, None, 0, ()))


def topic_plot_ids(topic: str | None) -> list[str | TopicPin]:
    """The `plots[].id` of the topic card `topic`, the first model section that
    lists any, an entry with a `query` as a `TopicPin`; empty for no topic or
    an unreadable card."""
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


def _section_plot_ids(card: Any, model: str) -> list[str | TopicPin]:
    try:
        plots = card.section(model).plots
    except Exception:  # noqa: BLE001 - no section for that model
        return []
    out: list[str | TopicPin] = []
    for p in plots:
        if not isinstance(p, dict) or "id" not in p:
            continue
        query = p.get("query")
        if isinstance(query, dict) and query:
            out.append(TopicPin(str(p["id"]), dict(query)))
        else:
            out.append(str(p["id"]))
    return out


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


def _boards(
    db: Session,
    project: Project,
    scopes: dict[str, tuple[BoardScope, str, str]],
) -> tuple[set[str], set[str], list[BoardLine]]:
    """The fingerprints, older slugs and lines of the boards of `scopes`
    (key: scope, its version, its name)."""
    fingerprints: set[str] = set()
    older: set[str] = set()
    lines: list[BoardLine] = []
    for scope, version, name in scopes.values():
        for entry in list_board(db, project, scope):
            fingerprints.add(entry.fingerprint)
            lines.append(
                BoardLine(title=entry.title, scope_name=name, origin=entry.origin)
            )
        _, old = board_slugs(db, project, scope, version)
        older |= old
    return fingerprints, older, lines


def newest_run_first(
    rows: Sequence[LedgerRow], created: Mapping[UUID, datetime | None]
) -> list[LedgerRow]:
    """`rows` with the networks of the newest run first (by `created`, the
    runs' creation stamps), networks of no run last, each network's rows in
    their order: the ledger lists networks by path, which puts an earlier
    run's `runs/1/` before `runs/2/`, while a turn's candidates are the
    first solved networks."""

    def key(row: LedgerRow) -> tuple[int, float, str]:
        run_id = row.network.run_id if row.network is not None else None
        stamp = created.get(run_id) if run_id is not None else None
        if stamp is None:
            return (1, 0.0, row.scope.id)
        return (0, -stamp.timestamp(), row.scope.id)

    return sorted(rows, key=key)


def _run_stamps(db: Session, rows: Sequence[LedgerRow]) -> dict[UUID, datetime | None]:
    run_ids = {
        row.network.run_id
        for row in rows
        if row.network is not None and row.network.run_id is not None
    }
    if not run_ids:
        return {}
    stamps = db.execute(select(Run.id, Run.created_at).where(Run.id.in_(run_ids)))
    return dict(stamps.tuples().all())


def read_plan_inputs(
    db: Session,
    project: Project,
    *,
    session_id: UUID | None,
    networks: Sequence[str] | None,
) -> PlanInputs:
    """Read what a decision needs. `networks` narrows the results boards read
    to those paths; None reads every ready network's. A study session's
    Inputs scope adds its input plots and board. The results rows come
    newest run first (`newest_run_first`), so a turn's candidates are the
    latest run's networks."""
    rows = project_ledger(project)
    rows = newest_run_first(rows, _run_stamps(db, rows))
    study_scope = (
        session_scope(db, project, session_id) if session_id is not None else None
    )
    if study_scope is not None:
        input_rows = input_ledger(study_scope, fetching=fetching_versions(db))
        queue_missing_inputs(db, input_rows)
        rows = [*rows, *input_rows]
    by_id = {row.row_id: row for row in rows}
    scopes: dict[str, tuple[BoardScope, str, str]] = {}
    wanted = set(networks) if networks is not None else None
    for row in rows:
        if (
            row.scope.kind == "network"
            and wanted is not None
            and row.scope.id not in wanted
        ):
            continue
        key = f"{row.scope.kind}:{row.scope.id}"
        if key not in scopes:
            scopes[key] = (row.scope, row.version, row.scope.name)
    fingerprints, older, board_lines = _boards(db, project, scopes)
    specs_text: str | None = None
    stage: Stage = "scoping"
    history = History(0, None, 0, ())
    turns: list[Turn] = []
    if session_id is not None:
        specs_text = peek_session_artifact(project, session_id, SPECS)
        stage = study_stage(db, project, session_id)
        history = session_history(db, session_id)
        turns = _turns(db, session_id)
    elif any(
        row.network and row.network.run_id and f"network:{row.scope.id}" in scopes
        for row in rows
    ):
        stage = "post-oracle"
    settled: dict[str, Any] = settled_entries(specs_text) if specs_text else {}
    topic = settled.get("topic_card")
    topic = str(topic) if isinstance(topic, str) and topic else None
    return PlanInputs(
        rows=by_id,
        inputs=[candidate_input(row) for row in rows],
        board_fingerprints=fingerprints,
        board_slugs_older=older,
        stage=stage,
        specs_text=specs_text,
        topic=topic,
        topic_plot_ids=topic_plot_ids(topic),
        study_scope=study_scope,
        landing=_landing_lines(db, project),
        board=board_lines,
        turns=turns,
        history=history,
    )
