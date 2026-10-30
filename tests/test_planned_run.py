"""The Inputs board: a study's planned run, its input plots over the API and
the agent, and the move to the run its study dispatches (lkslab/pypsa-app#496)."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import select

from pypsa_app.backend.agent.prompt import inputs_text
from pypsa_app.backend.api.routes.boards import router
from pypsa_app.backend.kernel.workdir import create_session_dir
from pypsa_app.backend.models import AgentSession, BoardChart, Task
from pypsa_app.backend.schemas.boards import BoardScope, ShowPlotItem
from pypsa_app.backend.services.agent import planned_run as planned
from pypsa_app.backend.services.agent.board_actions import show_plots_action
from pypsa_app.backend.services.agent.figures.gate import DEFAULT_CONSTANTS
from pypsa_app.backend.services.agent.figures.log import session_history, write_decision
from pypsa_app.backend.services.agent.planned_run import (
    carry_over,
    planned_run,
    resolve_any_row,
    study_inputs,
)
from pypsa_app.backend.services.agent.session import delete_agent_session
from pypsa_app.backend.services.agent.turn_input import _input_figures
from pypsa_app.backend.services.charts.board import item_from_row, list_board
from pypsa_app.backend.services.charts.ledger import LedgerRowNotFoundError
from pypsa_app.backend.services.datasets import queue
from pypsa_app.backend.services.datasets.store import dataset_state
from tests.helpers.bundle import bundle_run
from tests.helpers.storedata import write_demo_store
from tests.helpers.users import add_project, add_user, authenticate_as, editor_access

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User

GRID = "i06-transmission-grid"
PLANTS = "i05-existing-power-plants"


@pytest.fixture
def app(app_factory) -> FastAPI:  # type: ignore[no-untyped-def]
    return app_factory((router, "/projects"))


@pytest.fixture(autouse=True)
def _store(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> None:
    """The synthetic store under the test app's data dir, no backend."""
    write_demo_store()
    monkeypatch.setattr(queue, "_has_backend", lambda: False)


@pytest.fixture
def owner(db: Session) -> User:
    return add_user(db)


@pytest.fixture
def project(db: Session, owner: User) -> Project:
    return add_project(db, owner)


def _study(
    db: Session,
    owner: User,
    project: Project,
    *,
    countries: list[str] | None = None,
    skills: list[str] | None = None,
    study_type: str | None = None,
) -> AgentSession:
    """A session with the study skill in effect (the model loaded it), the
    tile it was opened from recorded or not."""
    session = AgentSession(
        user_id=owner.id,
        project_id=project.id,
        skills=["study"] if skills is None else skills,
        study_type=study_type,
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    keys = {"countries": {"value": countries, "why": "asked"}} if countries else {}
    folder = create_session_dir(project, session.id)
    (folder / "specs.yaml").write_text(
        yaml.safe_dump({"schema_version": 1, "keys": keys})
    )
    return session


def _client(app: FastAPI, user: User) -> TestClient:
    authenticate_as(app, user)
    return TestClient(app)


def _planned(session: AgentSession) -> BoardScope:
    return BoardScope(kind="planned", id=str(session.id))


def _row(session: AgentSession, slug: str) -> str:
    return f"inputs/planned/{session.id}#{slug}"


def test_a_study_has_a_planned_run_until_it_dispatches(
    app: FastAPI, db: Session, owner: User, project: Project
) -> None:
    client = _client(app, owner)
    assert client.get(f"/projects/{project.id}/planned-run").json() is None
    # A tile is not a study: the skill is, however it was loaded.
    _study(db, owner, project, skills=[], study_type="capacity-expansion")
    assert client.get(f"/projects/{project.id}/planned-run").json() is None
    _study(db, owner, project, skills=["playground"])
    assert client.get(f"/projects/{project.id}/planned-run").json() is None
    session = _study(db, owner, project, countries=["ES", "PT"])
    body = client.get(f"/projects/{project.id}/planned-run").json()
    assert body["session_id"] == str(session.id)
    assert body["countries"] == ["ES", "PT"]
    assert body["stage"] == "scoping"
    bundle_run(db, user=owner, project=project, session_id=session.id)
    assert planned_run(db, project) is None


def test_the_planned_ledger_lists_every_input_plot(
    app: FastAPI, db: Session, owner: User, project: Project
) -> None:
    session = _study(db, owner, project, countries=["DE"])
    rows = (
        _client(app, owner)
        .get(
            f"/projects/{project.id}/ledger",
            params={"kind": "planned", "id": str(session.id)},
        )
        .json()
    )
    assert [r["plot"]["number"] for r in rows] == list(range(1, 18))
    assert all(r["available"] for r in rows)
    assert all(r["plot"]["family"] == "inputs" for r in rows)
    grid = next(r for r in rows if r["plot"]["slug"] == GRID)
    assert grid["row_id"] == _row(session, GRID)
    assert grid["definition"]["query"]["window"] == {"countries": ["DE"]}
    assert grid["version"] == "osm:0.7"
    # the capacity by fuel is a figure of its own, framed like the maps
    fleet = next(r for r in rows if r["plot"]["slug"] == "i07-capacity-by-fuel")
    assert fleet["definition"]["source"] == "plant_fleet"
    assert fleet["definition"]["query"]["window"] == {"countries": ["DE"]}
    assert fleet["version"] == "powerplants:0.8.1"
    # the technology costs read the cost tables, framed on no countries
    costs = next(r for r in rows if r["plot"]["slug"] == "i16-technology-costs")
    assert costs["definition"]["source"] == "technology_assumptions"
    assert costs["definition"]["query"] == {}
    assert costs["version"].startswith("costs:")


def test_a_chosen_family_names_the_planned_entry(
    db: Session, owner: User, project: Project
) -> None:
    """A pin or a decision that changes what the chart shows titles the
    entry by it; a tuning that does not reads ", adjusted"."""
    session = _study(db, owner, project, countries=["DE"])
    row = resolve_any_row(db, project, _row(session, "i16-technology-costs"))
    steam = item_from_row(project, row, query={"family": "industry_steam"})
    assert steam.title == "Technology costs: Industrial steam, 100-200 °C — Planned run"
    fewer = item_from_row(project, row, query={"n": 2})
    assert fewer.title == "Technology costs — Planned run, adjusted"
    assert item_from_row(project, row).title == "Technology costs — Planned run"


def test_a_missing_dataset_is_named_and_its_fetch_queued(
    app: FastAPI, db: Session, owner: User, project: Project
) -> None:
    session = _study(db, owner, project)
    folder = dataset_state("powerplants", "0.8.1").files["powerplants.csv"].parent
    (folder / "manifest.json").unlink()
    rows = (
        _client(app, owner)
        .get(
            f"/projects/{project.id}/ledger",
            params={"kind": "planned", "id": str(session.id)},
        )
        .json()
    )
    plants = next(r for r in rows if r["plot"]["slug"] == PLANTS)
    assert not plants["available"]
    assert "not fetched yet" in plants["reason"]
    tasks = db.scalars(select(Task).where(Task.kind == "sync_datasets")).all()
    assert [t.payload["datasets"][0]["name"] for t in tasks] == ["powerplants"]


def test_an_unknown_scope_has_an_empty_ledger(
    app: FastAPI, db: Session, owner: User, project: Project
) -> None:
    client = _client(app, owner)
    for kind in ("planned", "run"):
        r = client.get(
            f"/projects/{project.id}/ledger",
            params={"kind": kind, "id": str(uuid.uuid4())},
        )
        assert r.status_code == 200
        assert r.json() == []


def test_the_agent_puts_an_input_plot_on_the_planned_board(
    app: FastAPI, db: Session, owner: User, project: Project
) -> None:
    session = _study(db, owner, project, countries=["DE"])
    access = editor_access(project, owner)
    result = show_plots_action(
        db, access, [ShowPlotItem(row_id=_row(session, GRID))], message_id=None
    )
    (shown,) = result.entries
    assert shown.scope_kind == "planned"
    assert shown.scope_id == str(session.id)
    board = (
        _client(app, owner)
        .get(
            f"/projects/{project.id}/board",
            params={"kind": "planned", "id": str(session.id)},
        )
        .json()
    )
    assert [e["title"] for e in board] == ["The transmission grid today — Planned run"]
    assert board[0]["version_drawn"] == "osm:0.7"
    with pytest.raises(LedgerRowNotFoundError):
        show_plots_action(
            db,
            access,
            [ShowPlotItem(row_id=f"inputs/planned/{uuid.uuid4()}#{GRID}")],
            message_id=None,
        )


def test_dispatch_moves_the_planned_board_reframed_on_the_run(
    app: FastAPI, db: Session, owner: User, project: Project
) -> None:
    session = _study(db, owner, project, countries=["DE"])
    access = editor_access(project, owner)
    show_plots_action(
        db,
        access,
        [
            ShowPlotItem(row_id=_row(session, GRID)),
            ShowPlotItem(
                row_id=_row(session, PLANTS),
                query={"window": {"bbox": [7.5, 53.2, 11.6, 55.3]}},
            ),
        ],
        message_id=None,
    )
    run = bundle_run(db, user=owner, project=project, session_id=session.id)
    run.config_snapshot = yaml.safe_dump({"countries": ["DE", "DK"]})
    db.commit()
    assert carry_over(db, project, session.id, run) == 2
    assert list_board(db, project, _planned(session)) == []
    moved = list_board(db, project, BoardScope(kind="run", id=str(run.id)))
    windows = {e.slug: e.definition["query"]["window"] for e in moved}
    assert windows[GRID] == {"countries": ["DE", "DK"]}
    # a map the user framed on a box keeps its frame
    assert windows[PLANTS] == {"bbox": [7.5, 53.2, 11.6, 55.3]}
    assert [e.position for e in moved] == [0, 1]
    assert {e.title for e in moved} == {
        "The transmission grid today — Run 1",
        "Existing power plants — Run 1, adjusted",
    }
    assert planned.session_scope(db, project, session.id).kind == "run"  # type: ignore[union-attr]


def test_a_run_without_a_config_snapshot_keeps_the_planned_frame(
    app: FastAPI, db: Session, owner: User, project: Project
) -> None:
    session = _study(db, owner, project, countries=["DE"])
    access = editor_access(project, owner)
    show_plots_action(
        db, access, [ShowPlotItem(row_id=_row(session, GRID))], message_id=None
    )
    run = bundle_run(db, user=owner, project=project, session_id=session.id)
    run.config_snapshot = None
    db.commit()
    assert carry_over(db, project, session.id, run) == 1
    (moved,) = list_board(db, project, BoardScope(kind="run", id=str(run.id)))
    assert moved.definition["query"]["window"] == {"countries": ["DE"]}


def test_a_deleted_session_takes_its_planned_board(
    app: FastAPI, db: Session, owner: User, project: Project
) -> None:
    session = _study(db, owner, project)
    show_plots_action(
        db,
        editor_access(project, owner),
        [ShowPlotItem(row_id=_row(session, GRID))],
        message_id=None,
    )
    delete_agent_session(session, db)
    assert db.scalars(select(BoardChart)).all() == []


def test_settled_countries_trigger_the_input_plots_once(
    app: FastAPI, db: Session, owner: User, project: Project
) -> None:
    session = _study(db, owner, project, countries=["ES", "PT"])
    inputs = study_inputs(db, project, session.id)
    assert inputs is not None
    assert _input_figures(db, session, inputs, "scoping") == (
        True,
        "countries",
        ("ES", "PT"),
    )
    write_decision(
        db,
        project_id=project.id,
        session_id=session.id,
        message_id=None,
        mode="event",
        provider="none",
        scored=(),
        answers=None,
        outcome=None,
        constants=DEFAULT_CONSTANTS,
        fired=(),
        cost=None,
        skipped="no_candidates",
        window=["ES", "PT"],
    )
    assert session_history(db, session.id).last_window == ("ES", "PT")
    assert _input_figures(db, session, inputs, "scoping") == (True, None, ("ES", "PT"))
    unsettled = _study(db, owner, project)
    plain = study_inputs(db, project, unsettled.id)
    assert _input_figures(db, unsettled, plain, "scoping") == (True, None, ())


def test_a_settled_scope_triggers_the_input_plots_once(
    app: FastAPI, db: Session, owner: User, project: Project
) -> None:
    session = _study(db, owner, project, countries=["DE"])
    inputs = study_inputs(db, project, session.id)
    assert inputs is not None

    def decided(stage: str) -> None:
        write_decision(
            db,
            project_id=project.id,
            session_id=session.id,
            message_id=None,
            mode="turn",
            provider="none",
            scored=(),
            answers=None,
            outcome=None,
            constants=DEFAULT_CONSTANTS,
            fired=(),
            cost=None,
            skipped=None,
            window=["DE"],
            stage=stage,
        )

    decided("scoping")
    assert session_history(db, session.id).last_stage == "scoping"
    assert _input_figures(db, session, inputs, "scoping") == (True, None, ("DE",))
    assert _input_figures(db, session, inputs, "pre-bundle") == (
        True,
        "scope",
        ("DE",),
    )
    decided("pre-bundle")
    assert _input_figures(db, session, inputs, "pre-bundle") == (True, None, ("DE",))


def test_the_landing_names_the_input_plots(
    app: FastAPI, db: Session, owner: User, project: Project
) -> None:
    session = _study(db, owner, project, countries=["DE"])
    text = "\n".join(inputs_text(study_inputs(db, project, session.id)))
    assert f"inputs/planned/{session.id}#<slug>" in text
    assert "framed on DE" in text
    assert "drawable: i01-built-up-areas" in text
    assert inputs_text(None) == []
