"""Seeding a solved record's Results board: the queue and the task body."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING, Any

import pytest
from sqlalchemy import select

from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import FigureDecision, Task, TaskStatus, User
from pypsa_app.backend.schemas.boards import BoardScope
from pypsa_app.backend.schemas.decision import (
    ChoiceAnswer,
    DecisionResponse,
    ScoreAnswer,
)
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.agent.figures.questions import SCALE
from pypsa_app.backend.services.charts.board import list_board
from pypsa_app.backend.services.networks.store import scan_project_networks
from pypsa_app.backend.tasks import figure_seed, short_tasks
from tests.helpers.git import mark_checkout
from tests.helpers.networks import (
    add_record_network,
    dispatch_network,
    solved,
    stamp_record,
)
from tests.helpers.users import add_project

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


@pytest.fixture(scope="module")
def solved_network() -> object:
    return solved(dispatch_network())


@pytest.fixture
def app(app_factory):  # type: ignore[no-untyped-def]
    return app_factory()


@pytest.fixture
def project(app, db: Session) -> Project:  # type: ignore[no-untyped-def]
    system = db.scalar(select(User).where(User.username == "system"))
    project = add_project(db, system)
    mark_checkout(project_dir(project))
    return project


def _entries(project: Project) -> list[Any]:
    return scan_project_networks(project, live=False).entries


def test_an_unsolved_record_is_not_seeded(project: Project, db: Session) -> None:
    add_record_network(project, "nets/raw.record", dispatch_network())
    assert figure_seed.queue_due_seeds(db, project, _entries(project)) == 0
    assert db.scalar(select(Task)) is None


def test_a_solved_record_is_seeded_once_per_version(
    project: Project, db: Session, solved_network: object
) -> None:
    rel = add_record_network(project, "nets/opt.record", solved_network)  # type: ignore[arg-type]
    stamp_record(project, rel, name="opt")
    entries = _entries(project)
    assert figure_seed.queue_due_seeds(db, project, entries) == 1
    assert figure_seed.queue_due_seeds(db, project, entries) == 0
    (task,) = db.scalars(select(Task)).all()
    assert task.kind == "seed_figures"
    assert task.status is TaskStatus.QUEUED
    assert task.payload == {"project_id": str(project.id), "path": rel}
    assert task.label == "Seed the Results board of opt"
    assert task.idempotency_key is not None
    assert task.idempotency_key.startswith("figure-seed:")


def test_the_listing_queues_both_followups_with_a_decision_model(
    project: Project, db: Session, solved_network: object
) -> None:
    from pypsa_app.backend.tasks import annotations

    rel = add_record_network(project, "nets/opt.record", solved_network)  # type: ignore[arg-type]
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-x")
    runtime_settings.set_value(db, runtime_settings.KEY_DECISION_MODEL, "jev-1")
    annotations.queue_record_followups(project, rel)
    kinds = sorted(t.kind for t in db.scalars(select(Task)).all())
    assert kinds == ["annotate", "seed_figures"]


def test_the_task_body_seeds_from_the_prior_without_a_decision_model(
    project: Project, db: Session, solved_network: object
) -> None:
    rel = add_record_network(project, "nets/opt.record", solved_network)  # type: ignore[arg-type]
    stamp_record(project, rel, name="opt")

    result = short_tasks._seed_figures({"project_id": str(project.id), "path": rel})

    assert result["provider"] == "none"
    board = list_board(db, project, BoardScope(kind="network", id=rel))
    assert board, "the prior alone seeds the board"
    assert {e.origin for e in board} == {"seeded"}
    assert result["entries"] == [str(e.id) for e in board]
    decision = db.get(FigureDecision, uuid.UUID(result["decision_id"]))
    assert decision is not None
    assert decision.mode == "seed"


def test_the_task_body_seeds_through_the_decision_model(
    project: Project,
    db: Session,
    solved_network: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rel = add_record_network(project, "nets/opt.record", solved_network)  # type: ignore[arg-type]
    stamp_record(project, rel, name="opt")
    runtime_settings.set_value(db, runtime_settings.KEY_API_KEY, "sk-x")
    runtime_settings.set_value(db, runtime_settings.KEY_DECISION_MODEL, "jev-1")
    asked: list[dict[str, Any]] = []

    def fake_decider(config: Any) -> Any:
        async def ask(state: str, questions: dict[str, Any]) -> DecisionResponse:
            asked.append({"model": config.model, "keys": list(questions)})
            answers: dict[str, Any] = {}
            for key, question in questions.items():
                if key == "pick":
                    first = question.options[0]
                    answers[key] = ChoiceAnswer(
                        type="choice", choice=first, probabilities={first: 1.0}
                    )
                else:
                    top = SCALE[-1]
                    answers[key] = ScoreAnswer(
                        type="score", position=top, probabilities={top: 1.0}
                    )
            return DecisionResponse(answers=answers, cost=0.00001)

        return ask

    monkeypatch.setattr(short_tasks, "jev_decider", fake_decider)

    result = short_tasks._seed_figures({"project_id": str(project.id), "path": rel})

    assert result["provider"] == "jev"
    assert asked
    assert asked[0]["model"] == "jev-1"
    assert "pick" in asked[0]["keys"]
    assert "act" not in asked[0]["keys"], "seed mode asks no dialogue questions"
    assert list_board(db, project, BoardScope(kind="network", id=rel))
