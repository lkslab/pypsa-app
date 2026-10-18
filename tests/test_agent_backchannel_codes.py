"""Back-channel refusals the agent branches on, driven through the real app.

The tool impls run over the in-process HTTP API (ASGI transport), so the
agent reads the bodies the app actually sends instead of hand-written fakes.
"""

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport
from sqlalchemy import select
from sqlalchemy.orm import Session

import pypsa_app.backend.api.routes.projects as projects_module
from agent_contract.schemas import ArmedMonitor, MonitorContext, ProjectDirInfo
from pypsa_app.backend.agent.deps import TurnDeps
from pypsa_app.backend.agent.tools import run_config_impl
from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.api.routes.projects import router as projects_router
from pypsa_app.backend.auth.credentials import mint_scoped_credential
from pypsa_app.backend.kernel.workdir import project_dir
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    BackendType,
    ComputeBackendRow,
    Project,
    ProjectMember,
    ProjectRole,
    User,
)
from pypsa_app.backend.schemas.project import WorkflowStatusResponse
from pypsa_app.backend.settings import API_V1_PREFIX
from tests.helpers.git import mark_checkout

AGENT_PREFIX = f"{API_V1_PREFIX}/agent"
BASE_URL = "http://app:8000"


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (agent_router, AGENT_PREFIX),
        (projects_router, "/api/v1/projects"),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
        exec_runtime="unsafe-process",
    )


def _mint_turn(db: Session, user: User, project: Project) -> str:
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.flush()
    turn = AgentMessage(session_id=session.id, role="user", parts={})
    db.add(turn)
    db.commit()
    return mint_scoped_credential(user.id, project.id, turn.id, kind="turn")


async def test_run_config_mid_clone_halts_on_the_clone_monitor(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`git init` has landed but the clone has recorded no sha yet: the run
    dispatch refuses as not ready and the turn halts on the clone monitor."""
    user = db.scalar(select(User).where(User.username == "system"))
    project = Project(name="p")
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.flush()
    backend = ComputeBackendRow(name="local", type=BackendType.LOCAL, is_active=True)
    db.add(backend)
    db.commit()
    app.state.backend_registry.register(backend)
    workdir = project_dir(project)
    mark_checkout(workdir)
    token = _mint_turn(db, user, project)

    async def cloning(_db: Session, _project: Project) -> WorkflowStatusResponse:
        return WorkflowStatusResponse(
            status="cloning",
            error=None,
            workflow_url=None,
            workflow_sha=None,
            branch=None,
        )

    monkeypatch.setattr(projects_module, "workflow_status", cloning)

    async with httpx.AsyncClient(
        transport=ASGITransport(app=app), base_url=BASE_URL
    ) as http:
        deps = TurnDeps(
            app_base_url=BASE_URL,
            turn_token=token,
            http=http,
            project=ProjectDirInfo(
                project_id=str(project.id), workflow_url=None, workdir=str(workdir)
            ),
            monitors=MonitorContext(
                armed=[
                    ArmedMonitor(
                        id="mon-1",
                        kind="task",
                        subject_id="task-1",
                        name="workflow clone",
                        started_at="2026-01-01T00:00:00",
                    )
                ]
            ),
        )

        result = await run_config_impl(deps, "config/config.yaml")

    assert "monitor mon-1" in result["error"]
    assert deps.halt == "monitor mon-1 armed on task workflow clone"
