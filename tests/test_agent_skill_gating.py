"""Visibility matrix for the four study toolsets: artifact, check, bundle, baseline.

Task 3 re-gates these from "the turn has a project" onto `active_skill == "study"`,
since every session already carries a project and the old gate never actually hid
anything. This file is the one place asserting the full light-vs-study matrix instead
of scattering it across the four per-tool test files.
"""

import httpx
import pytest

from agent.deps import TurnDeps
from agent.schemas import ProjectDirInfo
from tests.helpers.agent import tool_names

PROJECT_ID = "11111111-1111-1111-1111-111111111111"

STUDY_TOOLS = {
    "read_artifact",
    "write_artifact",
    "edit_artifact",
    "check_artifacts",
    "submit_bundle",
    "list_baseline_variants",
    "ensure_baseline",
    "get_baseline",
}

ALWAYS_ON_TOOLS = {"list_networks", "create_workspace", "save_report", "read_report"}


@pytest.fixture
def project() -> ProjectDirInfo:
    return ProjectDirInfo(
        project_id=PROJECT_ID,
        workflow_url="http://repo",
        workdir=f"/nonexistent/projects/{PROJECT_ID}",
    )


@pytest.fixture
async def http():
    async with httpx.AsyncClient() as client:
        yield client


async def test_study_tools_hidden_in_light_mode(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    """No active_skill, even with a project: none of the study tools show up."""
    deps = TurnDeps(
        app_base_url="http://app:8000", turn_token="tok", http=http, project=project
    )

    names = await tool_names(deps)

    assert names & STUDY_TOOLS == set()
    assert ALWAYS_ON_TOOLS <= names


async def test_study_tools_present_when_study_active(
    project: ProjectDirInfo, http: httpx.AsyncClient
) -> None:
    """active_skill='study' exposes every study tool alongside the always-on ones."""
    deps = TurnDeps(
        app_base_url="http://app:8000",
        turn_token="tok",
        http=http,
        project=project,
        active_skill="study",
    )

    names = await tool_names(deps)

    assert STUDY_TOOLS <= names
    assert ALWAYS_ON_TOOLS <= names
