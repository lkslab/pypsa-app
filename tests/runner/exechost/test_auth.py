"""Every route but `/health` demands the bearer secret."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.runner.exechost.helpers import (
    SECRET,
)
from tests.support.fakes.exec_host import DEFAULT_AUTH, exec_host_http

if TYPE_CHECKING:
    from pathlib import Path


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer wrong-wrong-wrong-wrong"},
        {"Authorization": f"Basic {SECRET}"},
        {"Authorization": SECRET},
    ],
)
async def test_bad_bearer_is_401(headers: dict[str, str], tmp_path: Path) -> None:
    async with exec_host_http(headers=headers, projects_root=tmp_path) as http:
        response = await http.get("/jobs/j", params={"workdir": str(tmp_path / "w")})
        call = await http.post(
            "/calls/stream",
            json={
                "argv": ["true"],
                "cwd": str(tmp_path),
                "timeout": 5,
                "output_cap": 100,
            },
        )

    assert response.status_code == 401
    assert response.json()["error"] == "UnauthorizedError"
    assert call.status_code == 401


async def test_health_needs_no_bearer(tmp_path: Path) -> None:
    async with exec_host_http(headers={}, projects_root=tmp_path) as http:
        response = await http.get("/health")

    assert response.status_code == 200
    assert response.json()["runtime"] == "unsafe-process"


async def test_correct_bearer_passes(tmp_path: Path) -> None:
    async with exec_host_http(projects_root=tmp_path) as http:
        response = await http.get("/jobs/j", params={"workdir": str(tmp_path / "w")})

    assert response.status_code == 404


async def test_a_request_expecting_another_runtime_is_refused(tmp_path: Path) -> None:
    headers = {**DEFAULT_AUTH, "X-Exec-Runtime": "microvm"}
    async with exec_host_http(headers=headers, projects_root=tmp_path) as http:
        job = await http.put("/jobs/j", json={"workdir_path": str(tmp_path / "w")})
        call = await http.post(
            "/calls/stream",
            json={
                "argv": ["true"],
                "cwd": str(tmp_path),
                "timeout": 5,
                "output_cap": 100,
            },
        )

    assert job.status_code == 503
    assert job.json()["error"] == "RuntimeUnavailableError"
    assert "unsafe-process" in job.json()["detail"]
    assert call.status_code == 503
    assert not (tmp_path / "w").exists()


async def test_a_request_expecting_the_hosts_runtime_passes(tmp_path: Path) -> None:
    headers = {**DEFAULT_AUTH, "X-Exec-Runtime": "unsafe-process"}
    async with exec_host_http(headers=headers, projects_root=tmp_path) as http:
        response = await http.get("/jobs/j", params={"workdir": str(tmp_path / "w")})

    assert response.status_code == 404
