"""Shared fakes and builders for the loop tests."""

import uuid

import pytest

from pypsa_app.backend.agent import networks_tools
from pypsa_app.backend.schemas.exec import ExecConfig
from pypsa_app.backend.schemas.network import NetworkEntry, ProjectNetworkListResponse
from pypsa_app.backend.schemas.turn import (
    ModelConfig,
    MonitorContext,
    ProjectDirInfo,
)
from pypsa_app.backend.services.agent.results import (
    AgentRunCreatedResponse,
)
from pypsa_app.backend.services.agent.turn_input import TurnInput
from tests.helpers.agent import make_turn
from tests.helpers.agent_services import stub_service

USER_ID = uuid.UUID("0000beef-0000-0000-0000-000000000000")


PROJECT_ID = uuid.UUID("dead0000-0000-0000-0000-000000000000")


SESSION_ID = uuid.UUID("5e550000-0000-0000-0000-000000000000")


CHAT = ModelConfig(
    model="claude-sonnet-4-5",
    api_key="k",
    base_url="https://api.anthropic.com/v1/",
)


def _request(
    prompt: str = "list my networks",
    history: list | None = None,
    skills: list[str] | None = None,
    monitors: MonitorContext | None = None,
    invoked_skills: list[str] | None = None,
) -> TurnInput:
    return make_turn(
        session_id=SESSION_ID,
        user_id=USER_ID,
        project_id=PROJECT_ID,
        prompt=prompt,
        history=history or [],
        skills=skills or [],
        invoked_skills=invoked_skills or [],
        monitors=monitors or MonitorContext(),
        model=CHAT,
    )


def _exec_request(
    project: ProjectDirInfo | None = None, skills: list[str] | None = None
) -> TurnInput:
    return make_turn(
        session_id=SESSION_ID,
        user_id=USER_ID,
        project_id=PROJECT_ID,
        prompt="run the workflow",
        skills=skills or [],
        model=CHAT,
        exec=ExecConfig(
            python="python3",
            timeout=30,
            output_cap=4096,
            default_repo_url="http://repo",
            dryrun_timeout=300,
            report_run_timeout=600,
        ),
        project=project
        or ProjectDirInfo(
            project_id=str(PROJECT_ID),
            workflow_url="http://repo",
            workdir="/nonexistent/projects/dead0000-0000-0000-0000-000000000000",
            stage="pre-bundle",
        ),
    )


def _created(name: str = "config.yaml") -> AgentRunCreatedResponse:
    return AgentRunCreatedResponse(
        run_id=RUN_ID, status="queued", name=name, monitor_id=MONITOR_ID
    )


RUN_ID = uuid.UUID("8a3a2e6e-0000-0000-0000-000000000000")


MONITOR_ID = uuid.UUID("00000000-0000-0000-0000-0000000000a1")


NETWORKS = ProjectNetworkListResponse(
    data=[
        NetworkEntry(
            path="results/a.record", state="ready", name="scenario-a", origin="upload"
        )
    ]
)


def _stub_networks(monkeypatch: pytest.MonkeyPatch):
    return stub_service(
        monkeypatch, networks_tools, "list_project_networks", returns=NETWORKS
    )
