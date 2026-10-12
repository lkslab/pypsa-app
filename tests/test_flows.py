"""The Prefect flows the background jobs run as.

Each flow is called directly under an ephemeral Prefect API with the service it
wraps monkeypatched, so what is pinned here is the result envelope — status,
task id, echoed request, sanitized error — and not the physics underneath.
"""

import uuid
from typing import Any

import prefect
import pytest

from pypsa_app.backend.process.command import GitError
from pypsa_app.backend.tasks import flows

pytestmark = pytest.mark.prefect


def test_the_workflow_clone_flow_hands_the_service_a_uuid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_clone(**kwargs: Any) -> str:
        seen.update(kwargs)
        return "abc1234"

    monkeypatch.setattr(flows, "clone_workflow", fake_clone)
    project_id = uuid.uuid4()

    result = flows.clone_workflow_flow(
        project_id=str(project_id), url="https://example.com/wf.git", ref=None
    )

    assert seen == {
        "project_id": project_id,
        "url": "https://example.com/wf.git",
        "ref": None,
    }
    assert result["status"] == "success"
    assert result["data"] == "abc1234"


def test_the_workflow_clone_flow_returns_an_error_result_on_a_git_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(**_kwargs: Any) -> str:
        msg = "repository not found"
        raise GitError(msg)

    monkeypatch.setattr(flows, "clone_workflow", boom)
    project_id = uuid.uuid4()

    result = flows.clone_workflow_flow(
        project_id=str(project_id), url="https://example.com/wf.git", ref=None
    )

    assert result["status"] == "error"
    assert result["error"] == "repository not found"


def test_the_workflow_clone_flow_sanitizes_an_os_error_before_returning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unlike a `GitError`, an `OSError`'s path-bearing text never reaches
    the client-facing error."""

    def boom(**_kwargs: Any) -> str:
        raise OSError("/etc/shadow")

    monkeypatch.setattr(flows, "clone_workflow", boom)
    project_id = uuid.uuid4()

    result = flows.clone_workflow_flow(
        project_id=str(project_id), url="https://example.com/wf.git", ref=None
    )

    assert result["status"] == "error"
    assert result["error"] == "A file system error occurred"


def test_every_flow_is_a_prefect_flow_that_persists_its_result() -> None:
    """Status polls read the persisted result, so no flow may opt out."""
    all_flows = [
        flows.clone_workflow_flow,
        flows.upload_network_flow,
        flows.upload_network_from_url_flow,
    ]

    for flow in all_flows:
        assert isinstance(flow, prefect.Flow)
        assert flow.persist_result is True
