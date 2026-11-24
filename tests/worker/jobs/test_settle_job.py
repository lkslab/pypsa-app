"""The settle job queues the project's record conversion after a passing verdict."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.support.agent_monitors import add_run, add_session, add_study_run
from tests.support.jobs import drain_jobs
from tests.support.networks import write_nc
from tests.support.study import study_for
from tests.support.users import add_project, add_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

from pypsa_app.backend import jobs
from pypsa_app.backend.models import Project, RunStatus
from pypsa_app.backend.workdir.paths import project_dir


def _settle(db: Session, status: RunStatus) -> Project:
    user = add_user(db)
    project = add_project(db, user)
    session = add_session(db, user, project)
    run = add_run(
        db,
        project=project,
        status=status,
        study_id=study_for(db, session).id,
        configfile="bundle.yaml",
    )
    add_study_run(db, session, run)
    write_nc(project_dir(project) / "study.nc")
    jobs.enqueue(db, "settle", run.id, group_key=None)
    db.commit()
    assert drain_jobs(kinds=("settle",)) == 1
    db.expire_all()
    return project


@pytest.mark.parametrize(
    ("status", "queued"),
    [
        (RunStatus.COMPLETED, True),
        (RunStatus.FAILED, False),
    ],
)
def test_only_a_pass_settle_queues_a_reconcile_job(
    db: Session, status: RunStatus, *, queued: bool
) -> None:
    project = _settle(db, status)

    assert (jobs.open_job(db, "reconcile", project.id) is not None) is queued
