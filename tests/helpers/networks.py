"""Shared upload/import helpers for the network ingest tests."""

from __future__ import annotations

from typing import TYPE_CHECKING

from tests.helpers.waiting import wait_for

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi.testclient import TestClient


def upload(client: TestClient, path: Path, project_id: str | None = None) -> str:
    """Upload ``path`` and return the queued task id.

    Absent ``project_id`` lands in the caller's personal project.
    """
    data = {"project_id": project_id} if project_id is not None else {}
    res = client.post(
        "/networks/",
        files={"file": (path.name, path.read_bytes(), "application/octet-stream")},
        data=data,
    )
    assert res.status_code == 202, res.text
    return res.json()["task_id"]


def await_task(client: TestClient, task_id: str) -> dict:
    """Poll a queued task until it settles, and return its result envelope."""

    def _check() -> dict | None:
        res = client.get(f"/tasks/status/{task_id}")
        assert res.status_code == 200, res.text
        body = res.json()
        if body["state"] in {"SUCCESS", "FAILURE"}:
            return body["result"] or {"status": "error", "error": body["error"]}
        return None

    return wait_for(
        _check, timeout=10.0, interval=0.05, message=f"task {task_id} never finished"
    )


def imported_network(client: TestClient, path: Path) -> dict:
    """Upload ``path``, wait for the import, and return the network resource."""
    result = await_task(client, upload(client, path))
    assert result["status"] == "success", result
    network_id = result["data"]["network_id"]
    res = client.get(f"/networks/{network_id}")
    assert res.status_code == 200, res.text
    return res.json()
