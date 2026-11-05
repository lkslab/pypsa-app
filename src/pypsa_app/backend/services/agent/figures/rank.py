"""The ranker's orchestration: plan a decision (read, ask, score, gate),
then commit what fired to the boards and the log (lkslab/pypsa-app#495).

`plan_figures` is read-only and async, started at turn begin beside the
chat model; it ends with the fired charts rendered (cache warm) but writes
nothing. `commit_figures` puts the fired entries on their boards, logs the
decision and says which entry, if any, gets a chart-ref card in the reply.
`rank_and_commit` is the one-call form the seed task and the event mode use.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.models import Project
from pypsa_app.backend.referee.specs import settled_entries
from pypsa_app.backend.schemas.boards import BoardScope
from pypsa_app.backend.schemas.decision import NoulAnswer
from pypsa_app.backend.services.agent.figures.candidates import build_candidates
from pypsa_app.backend.services.agent.figures.choices import chosen, read_choices
from pypsa_app.backend.services.agent.figures.context import read_plan_inputs
from pypsa_app.backend.services.agent.figures.digest import DigestInputs, build_digest
from pypsa_app.backend.services.agent.figures.gate import (
    DEFAULT_CONSTANTS,
    GateConstants,
    GateContext,
    GateOutcome,
    gate,
    score,
)
from pypsa_app.backend.services.agent.figures.log import (
    FiredEntry,
    mark_ignored,
    record_outcome,
    write_decision,
)
from pypsa_app.backend.services.agent.figures.questions import build_questions
from pypsa_app.backend.services.charts.board import (
    BoardItem,
    add_entries,
    item_from_row,
    list_board,
)

if TYPE_CHECKING:
    from collections.abc import Sequence
    from uuid import UUID

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import BoardChart
    from pypsa_app.backend.schemas.boards import ChartOrigin
    from pypsa_app.backend.schemas.decision import DecisionAnswer
    from pypsa_app.backend.services.agent.figures.candidates import Candidate
    from pypsa_app.backend.services.agent.figures.choices import Choices
    from pypsa_app.backend.services.agent.figures.context import PlanInputs
    from pypsa_app.backend.services.agent.figures.gate import Mode, Scored
    from pypsa_app.backend.services.agent.figures.provider import Decider

logger = logging.getLogger(__name__)

# A `mention` answer at or above this is the user referring to the figure.
MENTION_THRESHOLD = 0.5

__all__ = [
    "Committed",
    "Plan",
    "RankRequest",
    "commit_figures",
    "commit_plan",
    "plan_figures",
    "rank_and_commit",
]


@dataclass(frozen=True)
class RankRequest:
    """One decision to make."""

    project_id: UUID
    mode: Mode
    session_id: UUID | None = None
    message_id: UUID | None = None
    trigger: str | None = None
    networks: tuple[str, ...] | None = None
    """The record paths the decision is about (seed: one; event: the run's);
    None lets turn mode pick the newest solved networks."""
    decider: Decider | None = None
    provider: str = "none"
    """`jev`, `emulation` or `none`, for the log."""
    constants: GateConstants = DEFAULT_CONSTANTS
    user_asked: bool = False
    new_network: bool = False
    with_inputs: bool = True
    """Whether the study's input plots compete (a turn, the countries
    settling); a network's seed and a finished run are about results."""


@dataclass(frozen=True)
class Plan:
    """Layers 0 to 2 over one request; nothing written yet."""

    request: RankRequest
    inputs: PlanInputs | None
    candidates: Sequence[Candidate]
    digest: str
    answers: dict[str, DecisionAnswer] | None
    scored: Sequence[Scored]
    context: GateContext | None
    outcome: GateOutcome | None
    cost: float | None = None
    skipped: str | None = None
    items: dict[str, BoardItem] = field(default_factory=dict)
    """The fired candidates' rendered board items by alias."""
    choices: Choices = field(default_factory=dict)
    """The fields the candidates' plots left to the model, and their values."""

    @property
    def fired(self) -> tuple[Any, ...]:
        return self.outcome.fired if self.outcome is not None else ()


@dataclass(frozen=True)
class Committed:
    """What a decision put on the boards."""

    entries: list[BoardChart]
    ref: BoardChart | None
    decision_id: UUID


def _empty_plan(request: RankRequest, inputs: PlanInputs | None, why: str) -> Plan:
    return Plan(
        request=request,
        inputs=inputs,
        candidates=(),
        digest="",
        answers=None,
        scored=(),
        context=None,
        outcome=None,
        skipped=why,
    )


def _project(db: Session, project_id: UUID) -> Project:
    project = db.get(Project, project_id)
    if project is None:
        msg = "Project not found"
        raise DomainError(msg, status_code=404)
    return project


def _read(request: RankRequest) -> tuple[Project, PlanInputs]:
    with new_session() as db:
        project = _project(db, request.project_id)
        inputs = read_plan_inputs(
            db, project, session_id=request.session_id, networks=request.networks
        )
        db.expunge(project)
        return project, inputs


async def _ask(
    request: RankRequest,
    candidates: Sequence[Candidate],
    digest: str,
    inputs: PlanInputs,
    choices: Choices,
) -> tuple[dict[str, DecisionAnswer] | None, float | None, str | None]:
    """The provider's answers over every batch, or why there are none."""
    if request.decider is None:
        return None, None, "no_provider"
    answers: dict[str, DecisionAnswer] = {}
    cost: float | None = None
    try:
        for batch in build_questions(
            candidates,
            mode=request.mode,
            previous_fired=inputs.history.previous_fired,
            choices=choices,
        ):
            response = await request.decider(digest, batch)
            answers.update(response.answers)
            if response.cost is not None:
                cost = (cost or 0.0) + response.cost
    except Exception:
        logger.warning(
            "figure ranker: the decision provider failed",
            extra={"project_id": str(request.project_id), "mode": request.mode},
            exc_info=True,
        )
        return None, cost, "provider_failed"
    return answers, cost, None


def _render_fired(
    project: Project,
    inputs: PlanInputs,
    outcome: GateOutcome,
    answers: dict[str, DecisionAnswer] | None,
    choices: Choices,
    candidates: Sequence[Candidate],
) -> dict[str, BoardItem]:
    """The fired candidates' board items by alias, each rendered once (cache
    warm), with the topic's pin and the fields the model chose merged into
    the query; a candidate that refuses to render is dropped with a warning."""
    items: dict[str, BoardItem] = {}
    by_alias = {c.alias: c for c in candidates}
    for fired in outcome.fired:
        row = inputs.rows.get(fired.row_id)
        candidate = by_alias.get(fired.alias)
        if row is None or candidate is None:
            continue
        query = {**(candidate.query or {}), **chosen(answers, fired.alias, choices)}
        try:
            items[fired.alias] = item_from_row(project, row, query=query or None)
        except DomainError:
            logger.warning(
                "figure ranker: %s does not render", fired.row_id, exc_info=True
            )
    return items


async def plan_figures(request: RankRequest) -> Plan:
    """Layers 0 to 2: read, ask the provider, score, gate, render the fired
    charts. Never writes; never raises for a provider or render failure."""
    project, inputs = await asyncio.to_thread(_read, request)
    candidates = build_candidates(
        inputs.inputs,
        mode=request.mode,
        board_fingerprints=inputs.board_fingerprints,
        board_slugs_older=inputs.board_slugs_older,
        topic=inputs.topic,
        topic_plot_ids=inputs.topic_plot_ids,
        stage=inputs.stage,
        specs_text=inputs.specs_text,
        networks=list(request.networks) if request.networks is not None else None,
        with_inputs=request.with_inputs,
    )
    if not candidates:
        return _empty_plan(request, inputs, "no_candidates")
    choices = (
        await asyncio.to_thread(read_choices, project, candidates)
        if request.mode != "seed" and request.decider is not None
        else {}
    )
    settled = sorted(settled_entries(inputs.specs_text)) if inputs.specs_text else []
    digest = build_digest(
        DigestInputs(
            mode=request.mode,
            stage=inputs.stage,
            candidates=candidates,
            trigger=request.trigger,
            settled_keys=settled,
            landing=inputs.landing,
            board=inputs.board,
            turns=inputs.turns,
        )
    )
    answers, cost, why = await _ask(request, candidates, digest, inputs, choices)
    if answers is None and request.mode == "turn":
        # A plain turn has no breakpoint: the prior alone is no reason to interrupt.
        return Plan(
            request=request,
            inputs=inputs,
            candidates=candidates,
            digest=digest,
            answers=None,
            scored=(),
            context=None,
            outcome=None,
            cost=cost,
            skipped=why,
        )
    scored = score(candidates, answers, request.constants)
    context = GateContext(
        mode=request.mode,
        stage=inputs.stage,
        turn_index=inputs.history.turn_index,
        turns_since_figure=inputs.history.turns_since_figure,
        ignored=inputs.history.ignored,
        new_network=request.new_network,
        user_asked=request.user_asked,
    )
    outcome = gate(scored, context, request.constants, answers)
    items = await asyncio.to_thread(
        _render_fired, project, inputs, outcome, answers, choices, candidates
    )
    return Plan(
        request=request,
        inputs=inputs,
        candidates=candidates,
        digest=digest,
        answers=answers,
        scored=scored,
        context=context,
        outcome=outcome,
        cost=cost,
        skipped=why,
        items=items,
        choices=choices,
    )


def _note_mention(db: Session, project: Project, plan: Plan) -> None:
    """A yes to the `mention` question is an outcome on the previous
    decision's entries: the user referred to them."""
    answer = (plan.answers or {}).get("mention")
    if not isinstance(answer, NoulAnswer) or answer.p_yes < MENTION_THRESHOLD:
        return
    if plan.inputs is None:
        return
    for entry_id in plan.inputs.history.previous_entry_ids:
        try:
            record_outcome(db, project.id, uuid.UUID(entry_id), "mentioned")
        except ValueError:
            continue


def commit_figures(
    db: Session, project: Project, plan: Plan, *, suppress_ref: bool = False
) -> Committed:
    """Put the plan's fired charts on their boards, log the decision, and
    name the entry that gets a chart-ref card (none when `suppress_ref`, when
    the reply already drew figures itself)."""
    request = plan.request
    if request.session_id is not None:
        _note_mention(db, project, plan)
        mark_ignored(db, request.session_id)
    origin: ChartOrigin = "seeded" if request.mode == "seed" else "ranked"
    entries: list[BoardChart] = []
    fired_log: list[FiredEntry] = []
    ref: BoardChart | None = None
    for fired in plan.fired:
        item = plan.items.get(fired.alias)
        if item is None:
            continue
        (entry,) = add_entries(
            db, project, [item], origin=origin, message_id=request.message_id
        )
        entries.append(entry)
        fired_log.append(
            FiredEntry(
                entry_id=entry.id,
                row_id=fired.row_id,
                alias=fired.alias,
                tier=fired.tier,
                value=fired.value,
                title=entry.title,
            )
        )
        if fired.tier == "ref" and ref is None and not suppress_ref:
            ref = entry
    decision = write_decision(
        db,
        project_id=project.id,
        session_id=request.session_id,
        message_id=request.message_id,
        mode=request.mode,
        provider=request.provider if plan.answers is not None else "none",
        scored=plan.scored,
        answers=plan.answers,
        outcome=plan.outcome,
        constants=request.constants,
        fired=fired_log,
        cost=plan.cost,
        skipped=plan.skipped,
        window=_window(plan),
        stage=plan.inputs.stage if plan.inputs is not None else None,
    )
    return Committed(entries=entries, ref=ref, decision_id=decision.id)


def _window(plan: Plan) -> list[str] | None:
    """The countries the plan's input plots framed, empty for the default
    countries, None when the decision weighed no input plot."""
    if plan.inputs is None or plan.inputs.study_scope is None:
        return None
    if not plan.request.with_inputs:
        return None
    return list(plan.inputs.study_scope.countries or [])


def commit_plan(plan: Plan, *, suppress_ref: bool = False) -> Committed:
    """`commit_figures` on a session of its own, the entries detached. Two
    fired rows that draw one chart (the week and the horizon balance of a
    one-snapshot network) share one board row, detached once."""
    with new_session() as db:
        project = _project(db, plan.request.project_id)
        committed = commit_figures(db, project, plan, suppress_ref=suppress_ref)
        for entry in {id(e): e for e in committed.entries}.values():
            db.refresh(entry)
            db.expunge(entry)
        return committed


def landed_boards(
    project_id: UUID, networks: Sequence[str], run_ids: Sequence[str]
) -> dict[tuple[str, str], list[UUID]]:
    """The entries on the boards a finished run landed: each of `networks`'
    Results board and each run's compare board, keyed by `(kind, id)`, in
    board order; a board still empty (its seed not through yet) is left out.
    What the turn announcing the run tells the client to open."""
    scopes = [
        *(BoardScope(kind="network", id=path) for path in networks),
        *(BoardScope(kind="compare", id=run_id) for run_id in run_ids),
    ]
    with new_session() as db:
        project = _project(db, project_id)
        boards = {
            (scope.kind, scope.id): [e.id for e in list_board(db, project, scope)]
            for scope in scopes
        }
    return {scope: ids for scope, ids in boards.items() if ids}


async def rank_and_commit(
    request: RankRequest, *, suppress_ref: bool = False
) -> Committed:
    """`plan_figures` then `commit_figures` on a session of its own."""
    plan = await plan_figures(request)
    return await asyncio.to_thread(commit_plan, plan, suppress_ref=suppress_ref)
