"""The run row records the user who dispatched it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from pypsa_app.backend.models import Run
from pypsa_app.backend.services.runs.dispatch import RunCreateParams, dispatch_run
from tests.support.study import add_backend, local_git_repo, registered_project
from tests.support.users import add_user, editor_access

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session


async def test_a_dispatched_run_carries_the_acting_user(
    db: Session, tmp_path: Path
) -> None:
    user = add_user(db)
    project = registered_project(db, user, local_git_repo(tmp_path))

    run = await dispatch_run(
        db,
        access=editor_access(project, user),
        backend=add_backend(db),
        params=RunCreateParams(workflow=project.path),
    )

    assert db.get(Run, run.id).user_id == user.id
