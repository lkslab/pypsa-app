"""A run's compare members: which records, their names and order."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import NotFoundError
from pypsa_app.backend.models import AgentSession, Run, Study
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.boards.compare import run_members
from tests.support.agent_monitors import add_run
from tests.support.networks import stamp_run_record
from tests.support.users import add_project, add_user, admin_user, editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

EUR = "https://github.com/PyPSA/pypsa-eur"


def _setup(db: Session, model_id: str | None = "pypsa-eur") -> tuple[Project, Run]:
    project = add_project(db, admin_user(db))
    project.model_id = model_id
    db.commit()
    return project, add_run(db, project=project, workflow=EUR)


def _solved_path(scenario: str, horizon: str) -> str:
    return f"results/{scenario}/networks/solved_{horizon}.nc"


def _labels(db: Session, project: Project, run: Run) -> list[str]:
    return [m.label for m in run_members(db, project, run)]


def test_pathway_labels_by_horizon_ascending(db: Session) -> None:
    project, run = _setup(db)
    for h in ("2050", "2030", "2040"):
        stamp_run_record(project, run, _solved_path("base", h))
    members = run_members(db, project, run)
    assert [m.label for m in members] == ["2030", "2040", "2050"]
    assert {m.scenario for m in members} == {"base"}
    assert [m.horizon for m in members] == ["2030", "2040", "2050"]


def test_sensitivity_follows_study_order_reference_first(db: Session) -> None:
    project, run = _setup(db)
    session = AgentSession(user_id=add_user(db).id, project_id=project.id)
    db.add(session)
    db.commit()
    study = Study(
        project_id=project.id,
        session_id=session.id,
        specs={
            "scenarios": {
                "value": [
                    {"name": "reference", "varies": "-"},
                    {"name": "zeta", "varies": "x"},
                    {"name": "alpha", "varies": "y"},
                ],
                "why": "",
            }
        },
    )
    db.add(study)
    db.commit()
    run.study_id = study.id
    db.commit()
    for s in ("alpha", "zeta", "reference"):
        stamp_run_record(project, run, _solved_path(s, "2030"))
    assert _labels(db, project, run) == ["reference", "zeta", "alpha"]


def test_sensitivity_without_study_sorts_by_name(db: Session) -> None:
    project, run = _setup(db)
    for s in ("zeta", "alpha"):
        stamp_run_record(project, run, _solved_path(s, "2030"))
    assert _labels(db, project, run) == ["alpha", "zeta"]


def test_mixed_labels_scenario_and_horizon(db: Session) -> None:
    project, run = _setup(db)
    for s in ("b", "a"):
        for h in ("2040", "2030"):
            stamp_run_record(project, run, _solved_path(s, h))
    assert _labels(db, project, run) == ["a 2030", "a 2040", "b 2030", "b 2040"]


def test_intermediate_excluded(db: Session) -> None:
    project, run = _setup(db)
    stamp_run_record(project, run, _solved_path("base", "2030"))
    stamp_run_record(project, run, "resources/base/networks/composed_2030.nc")
    assert len(run_members(db, project, run)) == 1


def test_no_profile_falls_back_to_stems(db: Session) -> None:
    project, run = _setup(db, model_id=None)
    stamp_run_record(project, run, "out/zed.nc")
    stamp_run_record(project, run, "out/abc.nc")
    stamp_run_record(project, run, "out/unsolved.nc", done=False)
    members = run_members(db, project, run)
    assert [m.label for m in members] == ["abc", "zed"]
    assert all(m.scenario is None and m.horizon is None for m in members)


def test_unsolved_match_stays_a_member(db: Session) -> None:
    project, run = _setup(db)
    stamp_run_record(project, run, _solved_path("base", "2030"))
    stamp_run_record(project, run, _solved_path("base", "2040"), done=False)
    members = run_members(db, project, run)
    assert [m.profile.solved for m in members] == [True, False]


def test_other_runs_records_excluded(db: Session) -> None:
    project, run = _setup(db)
    other = add_run(db, project=project, workflow=EUR)
    stamp_run_record(project, run, _solved_path("base", "2030"))
    stamp_run_record(project, run, _solved_path("base", "2040"))
    stamp_run_record(project, other, _solved_path("base", "2050"))
    assert _labels(db, project, run) == ["2030", "2040"]


def test_unknown_run_is_404(db: Session) -> None:
    project, _ = _setup(db)
    access = editor_access(project)
    with pytest.raises(NotFoundError):
        boards.compare_view(db, access, str(uuid.uuid4()))
