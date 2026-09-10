"""Shared fixtures for the flow-level run tests: origins, projects, submission mocks."""

from __future__ import annotations

import subprocess
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any
from unittest.mock import Mock

from prefect.client.orchestration import get_client

from pypsa_app.backend.tasks import run_hpc

if TYPE_CHECKING:
    import pytest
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


def mock_snakedispatch_client(monkeypatch: pytest.MonkeyPatch) -> Mock:
    """A Snakedispatch client for the wrapper flow to submit through.

    Submission now happens inside the flow (in the background), not on the
    route, so this patches ``client_for_backend`` rather than the registry.
    A terminal status lets each submission return without entering the flow's
    poll loop.
    """
    client = Mock()
    client.create_job.side_effect = lambda job_id, _p: {
        "job_id": job_id,
        "state": "exited",
        "exit_code": 0,
    }
    monkeypatch.setattr(run_hpc, "client_for_backend", lambda _backend: client)
    return client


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


def wait_for_submit_calls(mock: Mock, count: int, timeout: float = 5.0) -> None:
    """Block until the flow's background submission has run ``count`` times."""
    deadline = time.monotonic() + timeout
    while mock.create_job.call_count < count:
        if time.monotonic() > deadline:
            msg = (
                f"create_job was called {mock.create_job.call_count} times, "
                f"expected {count}"
            )
            raise AssertionError(msg)
        time.sleep(0.02)


def new_flow_run(flow: Flow[..., Any]) -> FlowRun:
    """Register a flow run up front, so its id can be a Run's id."""
    with get_client(sync_client=True) as client:
        return client.create_flow_run(flow)
