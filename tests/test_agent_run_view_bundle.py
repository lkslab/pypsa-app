"""`build_run_view` of what the results analyst and the diagnostician read: a
run's kind, a bundle run's submission and scenarios, a failed run's log tail."""

from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend import settings as settings_module
from pypsa_app.backend.kernel.workdir import (
    project_dir,
    submission_dir,
    submission_file_relpath,
)
from pypsa_app.backend.models import Run, RunStatus
from pypsa_app.backend.services.agent import run_view as run_view_module
from pypsa_app.backend.services.agent.run_view import build_run_view
from tests.helpers.agent_monitors import add_session
from tests.helpers.git import mark_checkout
from tests.helpers.users import add_project, add_user

if TYPE_CHECKING:
    from pathlib import Path
    from typing import Any

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, Project


@pytest.fixture(autouse=True)
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module.settings, "data_dir", str(tmp_path))


def _setup(db: Session) -> tuple[AgentSession, Project]:
    user = add_user(db)
    project = add_project(db, user)
    return add_session(db, user, project), project


def _run(db: Session, session: AgentSession, project: Project, **fields: Any) -> Run:
    run = Run(
        id=uuid.uuid4(),
        agent_session_id=session.id,
        project_id=project.id,
        workflow="x",
        **fields,
    )
    db.add(run)
    db.commit()
    return run


def _view(db: Session, run: Run, session: AgentSession) -> dict[str, Any]:
    return build_run_view(db, run, session_id=session.id, log_lines=0).model_dump(
        mode="json"
    )


def test_a_study_runs_view_carries_its_kind_and_no_submission(
    engine_db: Session,
) -> None:
    session, project = _setup(engine_db)
    run = _run(
        engine_db,
        session,
        project,
        configfile="config/a.yaml",
        status=RunStatus.RUNNING,
    )

    body = _view(engine_db, run, session)

    assert body["kind"] == "study"
    assert {
        key: body[key]
        for key in (
            "model",
            "submission",
            "scenarios",
            "verdict",
            "failed_scenarios",
            "scenarios_file",
            "shared_resources",
            "staged_files",
        )
    } == {
        "model": None,
        "submission": None,
        "scenarios": [],
        "verdict": None,
        "failed_scenarios": [],
        "scenarios_file": None,
        "shared_resources": None,
        "staged_files": [],
    }


def test_a_failed_runs_view_carries_the_log_tail(
    engine_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The diagnostician reads the same lines the resume message shows."""
    monkeypatch.setattr(run_view_module, "log_tail", lambda _run: "boom: rule x")
    session, project = _setup(engine_db)
    run = _run(engine_db, session, project, status=RunStatus.FAILED, exit_code=1)

    body = _view(engine_db, run, session)

    assert body["log_tail"] == "boom: rule x"
    assert body["scenarios"] == []


def test_a_bundle_runs_view_names_its_scenarios(engine_db: Session) -> None:
    """The results analyst reads every scenario of the run's submission with
    the network its manifest declares, as far as it exists on disk."""
    session, project = _setup(engine_db)
    project.workflow_sha = "a" * 40
    engine_db.commit()
    mark_checkout(project_dir(project))
    solved = project_dir(project) / "results" / "reference" / "networks" / "solved.nc"
    solved.parent.mkdir(parents=True, exist_ok=True)
    solved.write_bytes(b"nc")
    scenarios_file = submission_file_relpath(session.id, 1, "scenarios.yaml")
    submission_dir(project, session.id, 1).joinpath("manifest.json").write_text(
        json.dumps(
            {
                "model": "pypsa-eur",
                "scenarios_file": scenarios_file,
                "shared_resources": {
                    "policy": "base",
                    "exclude": ["costs_"],
                    "reason": "shared",
                    "unshared_keys": [],
                },
                "scenarios": [
                    {
                        "name": "reference",
                        "verify": [
                            {
                                "stage": "solved",
                                "path": "results/reference/networks/solved.nc",
                            }
                        ],
                        # The settlement's findings: only warn and fail
                        # lines reach the analyst, a pass is noise to it.
                        "findings": [
                            {"level": "pass", "code": "cap-binding", "msg": "ok"},
                            {
                                "level": "warn",
                                "code": "cap-not-binding",
                                "msg": "slack",
                            },
                        ],
                    },
                    {
                        "name": "tight",
                        "verify": [
                            {
                                "stage": "solved",
                                "path": "results/tight/networks/solved.nc",
                            }
                        ],
                    },
                ],
                "failed_scenarios": ["tight"],
                "verdict": None,
            }
        )
    )
    run = _run(
        engine_db,
        session,
        project,
        kind="bundle",
        configfile=submission_file_relpath(session.id, 1, "config.yaml"),
        status=RunStatus.RUNNING,
    )

    body = _view(engine_db, run, session)

    assert body["kind"] == "bundle"
    assert body["model"] == "pypsa-eur"
    assert body["submission"] == 1
    assert body["configfile"] == run.configfile
    assert body["scenarios_file"] == scenarios_file
    assert [
        (s["name"], s["network_path"], s["verdict"]) for s in body["scenarios"]
    ] == [
        ("reference", "results/reference/networks/solved.nc", None),
        ("tight", None, None),
    ]
    assert body["scenarios"][0]["findings"] == [
        {"level": "warn", "code": "cap-not-binding", "msg": "slack"}
    ]
    assert body["scenarios"][1]["findings"] == []
    assert body["verdict"] is None
    assert body["failed_scenarios"] == ["tight"]
    assert body["shared_resources"]["policy"] == "base"
    assert body["log_tail"] is None
