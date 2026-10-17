"""Paths the caller sends are confined to the configured `projects_root`."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.runner.exechost.helpers import WORKDIR, SpawningTransport, backend, client

if TYPE_CHECKING:
    from pathlib import Path


def _call(cwd: str) -> dict[str, object]:
    return {"argv": ["echo", "hi"], "cwd": cwd, "timeout": 10, "output_cap": 1000}


async def test_run_cwd_outside_root_is_403(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    async with client(projects_root=str(root)) as http:
        response = await http.post("/calls/run", json=_call(str(tmp_path)))

    assert response.status_code == 403
    assert response.json()["error"] == "PathOutsideRootError"
    assert str(root) not in response.json()["detail"]


async def test_run_cwd_dotdot_escape_is_403(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    async with client(projects_root=str(root)) as http:
        response = await http.post("/calls/run", json=_call(f"{root}/.."))

    assert response.status_code == 403


async def test_run_cwd_inside_root_works(tmp_path: Path) -> None:
    async with client(projects_root=str(tmp_path)) as http:
        response = await http.post("/calls/run", json=_call(str(tmp_path)))

    assert response.status_code == 200


@pytest.mark.parametrize("route", ["/calls/run", "/calls/stream"])
async def test_relative_cwd_is_403(route: str, tmp_path: Path) -> None:
    async with client(projects_root=str(tmp_path)) as http:
        response = await http.post(route, json=_call("."))

    assert response.status_code == 403


async def test_write_text_cwd_outside_root_is_403(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    async with client(projects_root=str(root)) as http:
        response = await http.post(
            "/calls/write-text",
            json={"path": "a.txt", "content": "x", "cwd": str(tmp_path)},
        )

    assert response.status_code == 403
    assert not (tmp_path / "a.txt").exists()


async def test_relative_workdir_query_is_403() -> None:
    async with client(projects_root="/work") as http:
        response = await http.get("/jobs/job-1", params={"workdir": "project"})

    assert response.status_code == 403


async def test_workdir_query_outside_root_is_403() -> None:
    async with client(projects_root="/work") as http:
        response = await http.get("/jobs/job-1", params={"workdir": "/etc"})

    assert response.status_code == 403


async def test_put_job_workdir_outside_root_is_403() -> None:
    async with client(backend(SpawningTransport()), projects_root="/work") as http:
        response = await http.put("/jobs/job-1", json={"workdir_path": "/etc"})

    assert response.status_code == 403
    assert response.json()["error"] == "PathOutsideRootError"


async def test_workdir_inside_root_reaches_the_shell() -> None:
    async with client(projects_root="/work") as http:
        response = await http.get("/jobs/nope", params={"workdir": WORKDIR})

    assert response.status_code == 404
