"""The ranker's orchestration: a plan from a fake provider, and its commit."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import pytest

from pypsa_app.backend import settings as settings_module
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
    landed_boards,
    plan_figures,
    rank_and_commit,
)
from pypsa_app.backend.services.charts.board import (
    add_entries,
    item_from_row,
    list_board,
)
from pypsa_app.backend.services.charts.ledger import resolve_row
from tests.helpers.networks import (
    add_record_network,
    dispatch_network,
    solved,
    stamp_record,
    technology_network,
)
from tests.helpers.storedata import write_demo_store
from tests.helpers.users import add_project, add_user

if TYPE_CHECKING:
    from pathlib import Path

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


class _Choosing(_Decider):
    """Picks the candidate asked about a field, scores it `asked` and every
    other one `distracting`, and answers the field with `family`."""

    def __init__(self, family: str) -> None:
        super().__init__(level=0)
        self.family = family

    async def __call__(self, state: str, questions: dict[str, Any]) -> DecisionResponse:
        asked = [k for k in questions if k.endswith("_family")]
        if asked:
            self.pick = asked[0].split("_")[0]
        rest = {k: q for k, q in questions.items() if k not in asked}
        response = await super().__call__(state, rest)
        self.calls[-1]["keys"] = list(questions)
        answers = dict(response.answers)
        for key in asked:
            answers[key] = ChoiceAnswer(
                type="choice", choice=self.family, probabilities={self.family: 0.8}
            )
            score = f"s{key.split('_')[0][1:]}"
            answers[score] = ScoreAnswer(
                type="score", position=SCALE[4], probabilities={SCALE[4]: 1.0}
            )
        return DecisionResponse(answers=answers, cost=response.cost)


async def test_the_model_picks_the_technology_family_of_a_fired_cost_chart(
    engine_db: Session,
    project: Project,
    session: AgentSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # the dataset store and the project live under the test's own data dir,
    # never the developer's
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))
    write_demo_store()
    rel = add_record_network(project, "networks/heat.record", technology_network())
    stamp_record(project, rel, name="heat")
    decider = _Choosing("hydrogen_supply")
    committed = await rank_and_commit(
        RankRequest(
            project_id=project.id,
            mode="turn",
            session_id=session.id,
            networks=(rel,),
            decider=decider,
            provider="jev",
            constants=RELAXED,
        )
    )

    # one request: the family rode along with pick and the scores
    assert len(decider.calls) == 1
    (asked,) = [k for k in decider.calls[0]["keys"] if k.endswith("_family")]
    board = list_board(engine_db, project, BoardScope(kind="network", id=rel))
    (costs,) = [e for e in board if e.slug == "11-technology-assumptions"]
    assert costs.definition["query"] == {"family": "hydrogen_supply"}
    decision = engine_db.get(FigureDecision, committed.decision_id)
    assert decision is not None
    assert decision.gate["params"][asked]["choice"] == "hydrogen_supply"


async def test_the_model_picks_the_family_of_a_planned_runs_cost_chart(
    engine_db: Session,
    owner: User,
    project: Project,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))
    write_demo_store()
    study = AgentSession(user_id=owner.id, project_id=project.id, skills=["study"])
    engine_db.add(study)
    engine_db.commit()
    decider = _Choosing("industry_steam")
    committed = await rank_and_commit(
        RankRequest(
            project_id=project.id,
            mode="turn",
            session_id=study.id,
            networks=(),
            decider=decider,
            provider="jev",
            constants=RELAXED,
        )
    )

    # no network: the family is asked over every one the table holds
    (asked,) = [k for k in decider.calls[0]["keys"] if k.endswith("_family")]
    board = list_board(engine_db, project, BoardScope(kind="planned", id=str(study.id)))
    (costs,) = [e for e in board if e.slug == "i16-technology-costs"]
    assert costs.definition["source"] == "technology_assumptions"
    assert costs.definition["query"] == {"family": "industry_steam"}
    decision = engine_db.get(FigureDecision, committed.decision_id)
    assert decision is not None
    assert decision.gate["params"][asked]["choice"] == "industry_steam"


# the boards a finished run landed


def test_landed_boards_list_the_filled_boards_and_leave_empty_ones_out(
    engine_db: Session, project: Project, path: str
) -> None:
    """The turn announcing a finished run tells the client which of the
    landed boards hold entries: a seeded network board with its entry ids,
    never a board still empty (a compare board whose seed is not through)."""
    item = item_from_row(
        project, resolve_row(project, f"{path}#02-annual-energy-flows")
    )  # type: ignore[arg-type]
    (entry,) = add_entries(engine_db, project, [item], origin="seeded", message_id=None)

    landed = landed_boards(project.id, [path, "networks/none.record"], ["run-1"])

    assert landed == {("network", path): [entry.id]}
    assert landed_boards(project.id, [], ["run-1"]) == {}
