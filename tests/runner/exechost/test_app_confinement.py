"""Paths the caller sends are confined to the configured `projects_root`."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from tests.runner.exechost.helpers import (
    SpawningTransport,
    backend,
    backend_with_envs,
    client,
    env_store,
    project_with_lock,
    workdir,
)

if TYPE_CHECKING:
    from pathlib import Path


def _call(cwd: str) -> dict[str, object]:
    return {"argv": ["echo", "hi"], "cwd": cwd, "timeout": 10, "output_cap": 1000}


async def test_run_cwd_outside_root_is_403(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    async with client(projects_root=root) as http:
        response = await http.post("/calls/run", json=_call(str(tmp_path)))

    assert response.status_code == 403
    assert response.json()["error"] == "PathOutsideRootError"
    assert str(root) not in response.json()["detail"]


async def test_run_cwd_dotdot_escape_is_403(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    async with client(projects_root=root) as http:
        response = await http.post("/calls/run", json=_call(f"{root}/.."))

    assert response.status_code == 403


async def test_run_cwd_inside_root_works(tmp_path: Path) -> None:
    (tmp_path / "p").mkdir()
    async with client(projects_root=tmp_path) as http:
        response = await http.post("/calls/run", json=_call(str(tmp_path / "p")))

    assert response.status_code == 200


@pytest.mark.parametrize("route", ["/calls/run", "/calls/stream"])
async def test_relative_cwd_is_403(route: str, tmp_path: Path) -> None:
    async with client(projects_root=tmp_path) as http:
        response = await http.post(route, json=_call("."))

    assert response.status_code == 403


async def test_write_text_cwd_outside_root_is_403(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    async with client(projects_root=root) as http:
        response = await http.post(
            "/calls/write-text",
            json={"path": "a.txt", "content": "x", "cwd": str(tmp_path)},
        )

    assert response.status_code == 403
    assert not (tmp_path / "a.txt").exists()


async def test_relative_workdir_query_is_403(tmp_path: Path) -> None:
    async with client(projects_root=tmp_path) as http:
        response = await http.get("/jobs/job-1", params={"workdir": "project"})

    assert response.status_code == 403


async def test_workdir_query_outside_root_is_403(tmp_path: Path) -> None:
    async with client(projects_root=tmp_path) as http:
        response = await http.get("/jobs/job-1", params={"workdir": "/etc"})

    assert response.status_code == 403


async def test_put_job_workdir_outside_root_is_403(tmp_path: Path) -> None:
    async with client(backend(SpawningTransport()), projects_root=tmp_path) as http:
        response = await http.put("/jobs/job-1", json={"workdir_path": "/etc"})

    assert response.status_code == 403
    assert response.json()["error"] == "PathOutsideRootError"


async def test_workdir_inside_root_reaches_the_shell(tmp_path: Path) -> None:
    async with client(projects_root=tmp_path) as http:
        response = await http.get("/jobs/nope", params={"workdir": workdir(tmp_path)})

    assert response.status_code == 404


async def test_symlink_inside_root_pointing_out_is_403(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "escape").symlink_to(tmp_path)
    async with client(projects_root=root) as http:
        response = await http.post("/calls/run", json=_call(str(root / "escape")))

    assert response.status_code == 403


@pytest.mark.parametrize("suffix", ["", "/", "/p/.."])
async def test_the_root_itself_is_403(suffix: str, tmp_path: Path) -> None:
    root = tmp_path / "root"
    (root / "p").mkdir(parents=True)
    async with client(projects_root=root) as http:
        run = await http.post("/calls/run", json=_call(f"{root}{suffix}"))
        job = await http.get("/jobs/job-1", params={"workdir": f"{root}{suffix}"})

    assert run.status_code == 403
    assert job.status_code == 403


async def test_nul_byte_path_is_403(tmp_path: Path) -> None:
    async with client(projects_root=tmp_path) as http:
        run = await http.post("/calls/run", json=_call(f"{tmp_path}/a\x00b"))
        job = await http.get("/jobs/job-1", params={"workdir": f"{tmp_path}/a\x00b"})

    assert run.status_code == 403
    assert job.status_code == 403


async def test_ensure_env_workdir_outside_root_is_403(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    store, _ = env_store(tmp_path)
    outside = project_with_lock(tmp_path, "outside")
    async with client(backend_with_envs(store), projects_root=root) as http:
        response = await http.post("/envs/ensure", json={"workdir": str(outside)})

    assert response.status_code == 403
    assert response.json()["error"] == "PathOutsideRootError"
    assert not (tmp_path / "pixi" / "envs").exists()
