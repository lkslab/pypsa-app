"""The ranker's orchestration: a plan from a fake provider, and its commit."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend.models import AgentSession, FigureDecision, User
from pypsa_app.backend.schemas.boards import BoardScope
from pypsa_app.backend.schemas.decision import (
    ChoiceAnswer,
    DecisionResponse,
    NoulAnswer,
    ScoreAnswer,
)
from pypsa_app.backend.services.agent.figures.gate import GateConstants
from pypsa_app.backend.services.agent.figures.questions import SCALE
from pypsa_app.backend.services.agent.figures.rank import (
    RankRequest,
    plan_figures,
    rank_and_commit,
)
from pypsa_app.backend.services.charts.board import list_board
from tests.helpers.networks import (
    add_record_network,
    dispatch_network,
    solved,
    stamp_record,
)
from tests.helpers.users import add_project, add_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

SANKEY = "02-annual-energy-flows"
# A fresh scoping session at turn zero pays the early-turn surcharge and a
# brought-in network's 0.8 stage fit, which is the stingy start the design
# wants; these tests look past it at the mechanics.
RELAXED = GateConstants(
    early_extra=0.0,
    base_turn={"scoping": 0.3, "pre-bundle": 0.3, "post-oracle": 0.3},
)


@pytest.fixture(scope="module")
def solved_network() -> object:
    return solved(dispatch_network())


@pytest.fixture
def owner(engine_db: Session) -> User:
    return add_user(engine_db)


@pytest.fixture
def project(engine_db: Session, owner: User) -> Project:
    return add_project(engine_db, owner)


@pytest.fixture
def path(project: Project, solved_network: object) -> str:
    rel = add_record_network(project, "networks/opt.record", solved_network)  # type: ignore[arg-type]
    stamp_record(project, rel, name="opt")
    return rel


@pytest.fixture
def session(engine_db: Session, owner: User, project: Project) -> AgentSession:
    row = AgentSession(user_id=owner.id, project_id=project.id)
    engine_db.add(row)
    engine_db.commit()
    return row


class _Decider:
    """Answers every score with one level and `pick` with one alias."""

    def __init__(self, level: int, pick: str = "none", *, fail: bool = False) -> None:
        self.level = level
        self.pick = pick
        self.fail = fail
        self.calls: list[dict[str, Any]] = []

    async def __call__(self, state: str, questions: dict[str, Any]) -> DecisionResponse:
        self.calls.append({"state": state, "keys": list(questions)})
        if self.fail:
            msg = "provider down"
            raise RuntimeError(msg)
        answers: dict[str, Any] = {}
        for key, question in questions.items():
            if key == "pick":
                options = question.options
                probabilities = dict.fromkeys(options, 0.0)
                chosen = self.pick if self.pick in options else options[-1]
                probabilities[chosen] = 1.0
                answers[key] = ChoiceAnswer(
                    type="choice", choice=chosen, probabilities=probabilities
                )
            elif key == "act":
                answers[key] = ChoiceAnswer(
                    type="choice", choice="asking", probabilities={"asking": 1.0}
                )
            elif key in ("asks", "mention"):
                answers[key] = NoulAnswer(type="noul", p_yes=0.0)
            else:
                position = SCALE[self.level]
                answers[key] = ScoreAnswer(
                    type="score", position=position, probabilities={position: 1.0}
                )
        return DecisionResponse(answers=answers, cost=0.00002)


async def test_a_seed_without_a_provider_seeds_from_the_prior(
    engine_db: Session, project: Project, path: str
) -> None:
    committed = await rank_and_commit(
        RankRequest(project_id=project.id, mode="seed", networks=(path,))
    )

    board = list_board(engine_db, project, BoardScope(kind="network", id=path))
    assert board, "the prior alone seeds a board"
    assert {e.origin for e in board} == {"seeded"}
    assert committed.ref is None
    assert [e.id for e in committed.entries] == [e.id for e in board]
    decision = engine_db.get(FigureDecision, committed.decision_id)
    assert decision is not None
    assert decision.mode == "seed"
    assert decision.provider == "none"
    assert len(decision.fired) == len(board)


async def test_a_turn_without_a_provider_stays_silent(
    engine_db: Session, project: Project, path: str, session: AgentSession
) -> None:
    plan = await plan_figures(
        RankRequest(project_id=project.id, mode="turn", session_id=session.id)
    )
    assert plan.skipped == "no_provider"
    assert plan.outcome is None
    assert plan.candidates, "candidates were still built"


async def test_an_asked_level_answer_fires_a_chart_ref(
    engine_db: Session, project: Project, path: str, session: AgentSession
) -> None:
    decider = _Decider(level=4, pick="f1")
    committed = await rank_and_commit(
        RankRequest(
            project_id=project.id,
            mode="turn",
            session_id=session.id,
            decider=decider,
            provider="emulation",
            constants=RELAXED,
        )
    )

    assert decider.calls, "one request went out"
    assert "pick" in decider.calls[0]["keys"]
    assert committed.ref is not None
    assert committed.ref.origin == "ranked"
    board = list_board(engine_db, project, BoardScope(kind="network", id=path))
    assert board[0].id == committed.ref.id
    decision = engine_db.get(FigureDecision, committed.decision_id)
    assert decision is not None
    assert decision.provider == "emulation"
    assert decision.fired[0]["tier"] == "ref"
    assert decision.gate["dialogue"]["act"]["choice"] == "asking"
    assert decision.cost == pytest.approx(0.00002)


async def test_a_distracting_answer_fires_nothing(
    engine_db: Session, project: Project, path: str, session: AgentSession
) -> None:
    committed = await rank_and_commit(
        RankRequest(
            project_id=project.id,
            mode="turn",
            session_id=session.id,
            decider=_Decider(level=0),
            provider="emulation",
        )
    )
    assert committed.entries == []
    assert list_board(engine_db, project, BoardScope(kind="network", id=path)) == []
    decision = engine_db.get(FigureDecision, committed.decision_id)
    assert decision is not None
    assert decision.fired == []


async def test_a_provider_failure_falls_to_the_prior_at_an_event(
    engine_db: Session, project: Project, path: str, session: AgentSession
) -> None:
    committed = await rank_and_commit(
        RankRequest(
            project_id=project.id,
            mode="event",
            session_id=session.id,
            networks=(path,),
            decider=_Decider(level=4, fail=True),
            provider="jev",
            trigger="run finished",
        )
    )
    assert committed.entries, "the breakpoint fires board entries from the prior"
    decision = engine_db.get(FigureDecision, committed.decision_id)
    assert decision is not None
    assert decision.gate["skipped"] == "provider_failed"
    assert decision.provider == "none"


async def test_a_chart_on_the_board_is_not_offered_again(
    engine_db: Session, project: Project, path: str, session: AgentSession
) -> None:
    first = await rank_and_commit(
        RankRequest(project_id=project.id, mode="seed", networks=(path,))
    )
    before = {
        e.fingerprint
        for e in list_board(engine_db, project, BoardScope(kind="network", id=path))
    }
    plan = await plan_figures(
        RankRequest(
            project_id=project.id,
            mode="turn",
            session_id=session.id,
            decider=_Decider(level=4, pick="f1"),
            provider="emulation",
        )
    )
    fingerprints = {c.fingerprint for c in plan.candidates}
    assert not fingerprints & before
    assert len(first.entries) >= 1


async def test_suppressing_the_ref_keeps_the_board_entry(
    engine_db: Session, project: Project, path: str, session: AgentSession
) -> None:
    committed = await rank_and_commit(
        RankRequest(
            project_id=project.id,
            mode="turn",
            session_id=session.id,
            decider=_Decider(level=4, pick="f1"),
            provider="emulation",
            constants=RELAXED,
        ),
        suppress_ref=True,
    )
    assert committed.ref is None
    assert committed.entries


async def test_a_mention_on_the_next_turn_is_an_outcome_on_the_fired_entry(
    engine_db: Session, project: Project, path: str, session: AgentSession
) -> None:
    first = await rank_and_commit(
        RankRequest(
            project_id=project.id,
            mode="turn",
            session_id=session.id,
            decider=_Decider(level=4, pick="f1"),
            provider="emulation",
            constants=RELAXED,
        )
    )
    assert first.ref is not None

    class _Mentioning(_Decider):
        async def __call__(
            self, state: str, questions: dict[str, Any]
        ) -> DecisionResponse:
            response = await super().__call__(state, questions)
            if "mention" in questions:
                response.answers["mention"] = NoulAnswer(type="noul", p_yes=0.9)
            return response

    second = await rank_and_commit(
        RankRequest(
            project_id=project.id,
            mode="turn",
            session_id=session.id,
            decider=_Mentioning(level=0),
            provider="emulation",
        )
    )
    assert second.entries == []
    decision = engine_db.get(FigureDecision, first.decision_id)
    assert decision is not None
    engine_db.refresh(decision)
    assert "mentioned" in decision.outcome[str(first.ref.id)]
