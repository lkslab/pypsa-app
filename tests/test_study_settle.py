"""`settle_study_run`: a terminal run mapped to a verdict on its `StudyRun` row."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.models import (
    AgentSession,
    Run,
    RunJob,
    RunJobCauseClass,
    RunJobStatus,
    RunStatus,
    Study,
    StudyRun,
)
from pypsa_app.backend.services.study import settle as settle_module
from pypsa_app.backend.services.study.settle import (
    settle_given_up,
    settle_study_run,
)
from pypsa_app.backend.workdir.paths import project_dir
from tests.helpers.study import (
    MODEL,
    failed_run_with_job,
    local_git_repo,
    registered_project,
    study_for,
    study_run,
)
from tests.helpers.users import add_user

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project


@pytest.fixture
def app(app_factory):
    return app_factory()


SOLVED = "results/networks/solved.nc"
PREPARED = "results/networks/prepared.nc"
COLLECTED = "results/summary.csv"


def _study(db: Session, tmp_path: Path) -> tuple[Project, Study]:
    user = add_user(db)
    project = registered_project(db, user, local_git_repo(tmp_path))
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    return project, study_for(db, session)


def _touch(project: Project, relpath: str) -> None:
    path = project_dir(project) / relpath
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")


def _codes(row: StudyRun) -> list[tuple[str, str]]:
    return [(f["level"], f["code"]) for f in row.findings]


def test_a_completed_run_with_every_verify_network_present_passes(
    db: Session, tmp_path: Path
) -> None:
    project, study = _study(db, tmp_path)
    for path in (SOLVED, PREPARED, COLLECTED):
        _touch(project, path)
    run = study_run(
        db,
        study=study,
        verify=[("solved", SOLVED), ("prepared", PREPARED), ("collected", COLLECTED)],
    )

    row = settle_study_run(db, run)

    assert row.run_id == run.id
    assert row.verdict == "pass"
    assert row.cause is None
    assert row.settled_at is not None
    assert row.findings == [
        {"level": "pass", "code": "network-present", "msg": path}
        for path in (SOLVED, PREPARED, COLLECTED)
    ]


@pytest.mark.parametrize("stage", ["solved", "prepared"])
def test_a_missing_solved_or_prepared_network_fails(
    db: Session, tmp_path: Path, stage: str
) -> None:
    project, study = _study(db, tmp_path)
    _touch(project, COLLECTED)
    run = study_run(db, study=study, verify=[(stage, SOLVED), ("collected", COLLECTED)])

    row = settle_study_run(db, run)

    assert row.verdict == "fail"
    assert row.findings[0] == {
        "level": "fail",
        "code": "network-missing",
        "msg": SOLVED,
    }


def test_a_missing_collected_network_only_warns(db: Session, tmp_path: Path) -> None:
    project, study = _study(db, tmp_path)
    _touch(project, SOLVED)
    run = study_run(
        db, study=study, verify=[("solved", SOLVED), ("collected", COLLECTED)]
    )

    row = settle_study_run(db, run)

    assert row.verdict == "pass"
    assert _codes(row) == [("pass", "network-present"), ("warn", "network-missing")]


@pytest.mark.parametrize("path", ["results/networks", "../outside.nc", "/etc/passwd"])
def test_a_directory_or_refused_path_counts_as_missing(
    db: Session, tmp_path: Path, path: str
) -> None:
    project, study = _study(db, tmp_path)
    (project_dir(project) / "results" / "networks").mkdir(parents=True)
    run = study_run(db, study=study, verify=[("solved", path)])

    row = settle_study_run(db, run)

    assert row.verdict == "fail"
    assert _codes(row) == [("fail", "network-missing")]


def test_a_completed_run_without_verify_skips(db: Session, tmp_path: Path) -> None:
    _project, study = _study(db, tmp_path)
    run = study_run(db, study=study)

    row = settle_study_run(db, run)

    assert row.verdict == "pass"
    assert _codes(row) == [("skip", "no-network-declared")]


@pytest.mark.parametrize(
    ("cause_class", "verdict"),
    [
        (RunJobCauseClass.EXTERNAL_TRANSIENT, "transient"),
        (RunJobCauseClass.SCHEDULER_INFRA, "infra-error"),
        (RunJobCauseClass.CONFIG, "fail"),
        (RunJobCauseClass.INPUT_DATA, "fail"),
        (RunJobCauseClass.SOLVER, "fail"),
        (RunJobCauseClass.RESOURCE_KILL, "fail"),
        (RunJobCauseClass.UNKNOWN, "fail"),
    ],
)
def test_a_failed_run_takes_its_verdict_from_the_failed_jobs_cause_class(
    db: Session,
    tmp_path: Path,
    cause_class: RunJobCauseClass,
    verdict: str,
) -> None:
    run, _project, _session = failed_run_with_job(
        db, tmp_path, cause_class, "HTTP 503 from the data server"
    )

    row = settle_study_run(db, run)

    assert row.verdict == verdict
    assert row.cause == cause_class
    (finding,) = row.findings
    assert finding["level"] == "warn"
    assert finding["code"] == cause_class.value
    assert finding["msg"] == "HTTP 503 from the data server"


def test_a_failed_job_without_a_cause_text_still_names_one(
    db: Session, tmp_path: Path
) -> None:
    run, _project, _session = failed_run_with_job(
        db, tmp_path, RunJobCauseClass.EXTERNAL_TRANSIENT, None
    )

    row = settle_study_run(db, run)

    assert row.verdict == "transient"
    assert row.findings[0]["msg"] == "solve failed: external-transient"


def test_a_failed_run_without_a_job_fails_with_no_cause(
    db: Session, tmp_path: Path
) -> None:
    run, _project, _session = failed_run_with_job(db, tmp_path, None)

    row = settle_study_run(db, run)

    assert row.verdict == "fail"
    assert row.cause is None
    assert row.findings == []


def test_a_failed_job_with_no_cause_class_fails_with_no_cause(
    db: Session, tmp_path: Path
) -> None:
    run, _project, _session = failed_run_with_job(db, tmp_path, None)
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule="solve",
            status=RunJobStatus.FAILED,
        )
    )
    db.commit()
    db.refresh(run)

    row = settle_study_run(db, run)

    assert (row.verdict, row.cause, row.findings) == ("fail", None, [])


def test_a_crashed_run_is_an_infra_error(db: Session, tmp_path: Path) -> None:
    _project, study = _study(db, tmp_path)
    run = study_run(db, study=study, status=RunStatus.CRASHED)

    row = settle_study_run(db, run)

    assert row.verdict == "infra-error"
    assert row.cause is None
    assert _codes(row) == [("warn", "run-crashed")]


def test_a_cancelled_run_is_an_infra_error_with_the_cancel_message(
    db: Session, tmp_path: Path
) -> None:
    _project, study = _study(db, tmp_path)
    run = study_run(db, study=study, status=RunStatus.CANCELLED)

    row = settle_study_run(db, run)

    assert row.verdict == "infra-error"
    assert row.findings == [
        {
            "level": "warn",
            "code": "run-cancelled",
            "msg": "The run was cancelled before it finished",
        }
    ]


def test_a_run_without_its_study_run_row_gets_one_marked_unlinked(
    db: Session, tmp_path: Path
) -> None:
    project, study = _study(db, tmp_path)
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="w",
        status=RunStatus.COMPLETED,
        study_id=study.id,
    )
    db.add(run)
    db.commit()
    db.refresh(run)

    row = settle_study_run(db, run)
    db.commit()

    assert db.get(StudyRun, run.id) is row
    assert row.study_id == study.id
    assert (row.bundle, row.verify) == ({}, [])
    assert row.submitted_at == run.created_at
    assert row.verdict == "infra-error"
    assert _codes(row) == [("fail", "study-run-unlinked")]


def test_a_run_whose_project_is_gone_settles_infra_error(
    db: Session, tmp_path: Path
) -> None:
    _project, study = _study(db, tmp_path)
    run = study_run(db, study=study)
    run.project_id = uuid.uuid4()
    db.commit()

    row = settle_study_run(db, run)

    assert row.verdict == "infra-error"
    assert _codes(row) == [("fail", "project-missing")]


def test_an_internal_error_settles_infra_error_and_never_raises(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _project, study = _study(db, tmp_path)
    run = study_run(db, study=study)

    def boom(*_args: object) -> None:
        raise RuntimeError

    monkeypatch.setattr(settle_module, "_compute", boom)

    row = settle_study_run(db, run)

    assert row.verdict == "infra-error"
    assert _codes(row) == [("fail", "settlement-error")]


def test_settlement_is_idempotent_and_keeps_the_bundle_snapshot(
    db: Session, tmp_path: Path
) -> None:
    project, study = _study(db, tmp_path)
    _touch(project, SOLVED)
    run = study_run(db, study=study, verify=[("solved", SOLVED)])

    first = settle_study_run(db, run)
    db.commit()
    findings = list(first.findings)
    second = settle_study_run(db, run)
    db.commit()

    assert second is first
    assert second.findings == findings
    assert second.verdict == "pass"
    assert second.bundle == {"model": MODEL}
    assert second.verify == [{"stage": "solved", "path": SOLVED}]
    assert db.query(StudyRun).count() == 1


def test_settle_given_up_writes_an_infra_error_with_the_attempts(
    db: Session, tmp_path: Path
) -> None:
    _project, study = _study(db, tmp_path)
    run = study_run(db, study=study)

    settle_given_up(db, run.id, 4)
    db.commit()

    row = db.get(StudyRun, run.id)
    assert row is not None
    assert row.verdict == "infra-error"
    assert row.findings == [
        {
            "level": "fail",
            "code": "settlement-gave-up",
            "msg": "settlement gave up after 4 attempts",
        }
    ]
    assert row.bundle == {"model": MODEL}
