"""A run dispatch refused mid-clone, driven through the real services.

The tool impl runs over the services it calls (`agent.calls`), so the agent
reads the refusal the app actually raises instead of a hand-written fake.
"""

import pytest
from fastapi import FastAPI
from sqlalchemy.orm import Session

from pypsa_app.backend.agent import calls
from pypsa_app.backend.agent.exec_tools import run_config_impl
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import BackendType, ComputeBackendRow, Project
from pypsa_app.backend.schemas.project import WorkflowStatusResponse
from pypsa_app.backend.schemas.turn import ArmedMonitor, MonitorContext, ProjectDirInfo
from tests.helpers.agent import deps_for
from tests.helpers.git import mark_checkout
from tests.helpers.users import add_project, add_user


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(mode="server")


async def test_run_config_mid_clone_halts_on_the_clone_monitor(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`git init` has landed but the clone has recorded no sha yet: the run
    dispatch refuses as not ready and the turn halts on the clone monitor."""
    user = add_user(db)
    project = add_project(db, user)
    backend = ComputeBackendRow(name="local", type=BackendType.LOCAL, is_active=True)
    db.add(backend)
    db.commit()
    registry = app.state.backend_registry
    registry.register(backend)
    workdir = project_dir(project)
    mark_checkout(workdir)

    async def cloning(_db: Session, _project: Project) -> WorkflowStatusResponse:
        return WorkflowStatusResponse(
            status="cloning",
            error=None,
            workflow_url=None,
            workflow_sha=None,
            branch=None,
        )

    monkeypatch.setattr(calls, "workflow_status", cloning)
    deps = deps_for(
        db,
        user=user,
        project_row=project,
        registry=registry,
        project=ProjectDirInfo(
            project_id=str(project.id), workflow_url=None, workdir=str(workdir)
        ),
        monitors=MonitorContext(
            armed=[
                ArmedMonitor(
                    id="mon-1",
                    kind="task",
                    subject_id="task-1",
                    name=calls.WORKFLOW_CLONE_TASK_NAME,
                    started_at="2026-01-01T00:00:00",
                )
            ]
        ),
    )

    result = await run_config_impl(deps, "config/config.yaml")

    assert "monitor mon-1" in result["error"]
    assert deps.halt == "monitor mon-1 armed on task workflow clone"
