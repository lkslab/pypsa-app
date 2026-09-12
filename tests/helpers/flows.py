"""Shared fixtures for the flow-level run tests: origins, projects, flow runs."""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

from prefect.client.orchestration import get_client

if TYPE_CHECKING:
    from fastapi.testclient import TestClient
    from prefect import Flow
    from prefect.client.schemas.objects import FlowRun


def local_git_origin() -> str:
    """A throwaway git remote with one commit, for a local run to clone."""
    repo = Path(tempfile.mkdtemp(prefix="pypsa-app-test-origin-"))
    for args in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "t@example.invalid"],
        ["git", "config", "user.name", "t"],
    ):
        subprocess.run(args, cwd=repo, check=True, capture_output=True)
    (repo / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True
    )
    return str(repo)


def create_project(client: TestClient) -> str:
    res = client.post("/projects/", json={"name": "p"})
    assert res.status_code == 201, res.text
    return res.json()["id"]


def create_project_full(client: TestClient) -> str:
    res = client.post(
        "/api/v1/projects/",
        headers={"Accept": "application/json"},
        json={"name": "p"},
    )
    assert res.status_code == 201, res.text
    return res.json()["id"]


def new_flow_run(
    flow: Flow[..., Any], parameters: dict[str, Any] | None = None
) -> FlowRun:
    """Register a flow run up front, so its id can be a Run's id."""
    with get_client(sync_client=True) as client:
        return client.create_flow_run(flow, parameters=parameters)
