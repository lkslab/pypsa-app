"""ASGI tests for the launcher's six-route HTTP contract.

Every test drives `create_app(LauncherConfig(transport="process",
local_runtime="unsafe-process", ...))` over a temporary git checkout, through
an `httpx.ASGITransport` client, with only `pixi` faked (`write_fake_pixi`).
`ASGITransport` does not send lifespan events on its own, so
`_launcher_client` runs `app.router.lifespan_context` by hand around the
client's lifetime.
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import TYPE_CHECKING

import pytest
from httpx import ASGITransport, AsyncClient

from snakedispatch.config import CONFIG_PATH_ENV_VAR, LauncherConfig
from snakedispatch.main import create_app
from snakedispatch.transports.process import ProcessTransport
from tests.helpers.git import git
from tests.snakedispatch.fakes import write_fake_pixi

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from snakedispatch.models import Runtime

JOB_ID = "job-1"


def _init_git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    git("init", cwd=path)
    (path / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    git("add", "-A", cwd=path)
    git("commit", "-m", "initial", cwd=path)


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    wd = tmp_path / "workdir"
    _init_git_repo(wd)
    return wd


@contextlib.asynccontextmanager
async def _launcher_client(
    tmp_path: Path,
    *,
    raise_app_exceptions: bool = True,
    local_runtime: Runtime = "unsafe-process",
    **pixi_kwargs: object,
) -> AsyncIterator[AsyncClient]:
    pixi_dir = tmp_path / "pixi_home"
    pixi_dir.mkdir(exist_ok=True)
    pixi = write_fake_pixi(pixi_dir, **pixi_kwargs)
    config = LauncherConfig(
        pixi_path=str(pixi), launch_timeout=5.0, local_runtime=local_runtime
    )
    app = create_app(config)
    async with app.router.lifespan_context(app):
        transport = ASGITransport(app=app, raise_app_exceptions=raise_app_exceptions)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client


async def _wait_for_exit(
    client: AsyncClient, job_id: str, workdir: Path, *, timeout_s: float = 10.0
) -> dict:
    elapsed = 0.0
    resp = await client.get(f"/jobs/{job_id}", params={"workdir": str(workdir)})
    data = resp.json()
    while data["state"] != "exited" and elapsed < timeout_s:
        await asyncio.sleep(0.1)
        elapsed += 0.1
        resp = await client.get(f"/jobs/{job_id}", params={"workdir": str(workdir)})
        data = resp.json()
    assert data["state"] == "exited", f"job never exited in time: {data}"
    return data


class TestCreateJob:
    async def test_creates_then_repeats_with_same_job_id(
        self, tmp_path: Path, workdir: Path
    ) -> None:
        async with _launcher_client(tmp_path, sleep=0.2) as client:
            resp1 = await client.put(
                f"/jobs/{JOB_ID}", json={"workdir_path": str(workdir)}
            )
            assert resp1.status_code == 201
            assert resp1.json()["job_id"] == JOB_ID

            resp2 = await client.put(
                f"/jobs/{JOB_ID}", json={"workdir_path": str(workdir)}
            )
            assert resp2.status_code == 200
            assert resp2.json()["job_id"] == JOB_ID

    async def test_bad_job_id_is_422(self, tmp_path: Path, workdir: Path) -> None:
        async with _launcher_client(tmp_path) as client:
            resp = await client.put(
                "/jobs/_leading-underscore-is-not-alnum",
                json={"workdir_path": str(workdir)},
            )
            assert resp.status_code == 422

    async def test_relative_workdir_is_422(self, tmp_path: Path) -> None:
        async with _launcher_client(tmp_path) as client:
            resp = await client.put(
                f"/jobs/{JOB_ID}", json={"workdir_path": "relative/path"}
            )
            assert resp.status_code == 422

    async def test_second_job_in_a_busy_workdir_is_409(
        self, tmp_path: Path, workdir: Path
    ) -> None:
        async with _launcher_client(tmp_path, sleep=30.0) as client:
            await client.put(f"/jobs/{JOB_ID}", json={"workdir_path": str(workdir)})

            resp = await client.put("/jobs/job-2", json={"workdir_path": str(workdir)})

            assert resp.status_code == 409
            assert (
                resp.json()["detail"] == "Another run is still active in this project"
            )

            await client.post(
                f"/jobs/{JOB_ID}/cancel", params={"workdir": str(workdir)}
            )

    async def test_unlock_line_precedes_the_main_invocation_in_the_argv_log(
        self, tmp_path: Path, workdir: Path
    ) -> None:
        argv_log = tmp_path / "argv.log"
        async with _launcher_client(tmp_path, sleep=0.1, argv_log=argv_log) as client:
            await client.put(f"/jobs/{JOB_ID}", json={"workdir_path": str(workdir)})
            await _wait_for_exit(client, JOB_ID, workdir)

        lines = argv_log.read_text().splitlines()
        assert lines[0] == "--unlock"
        assert lines.index("--unlock") < lines.index("--rerun-incomplete")


class TestGetJob:
    async def test_reports_lifecycle_to_exited(
        self, tmp_path: Path, workdir: Path
    ) -> None:
        async with _launcher_client(
            tmp_path, lines=["line one", "line two"], sleep=0.5
        ) as client:
            create_resp = await client.put(
                f"/jobs/{JOB_ID}", json={"workdir_path": str(workdir)}
            )
            assert create_resp.json()["state"] == "running"

            final = await _wait_for_exit(client, JOB_ID, workdir)
            assert final["exit_code"] == 0

    async def test_unknown_job_is_404(self, tmp_path: Path, workdir: Path) -> None:
        async with _launcher_client(tmp_path) as client:
            resp = await client.get(f"/jobs/{JOB_ID}", params={"workdir": str(workdir)})
            assert resp.status_code == 404

    async def test_relative_workdir_is_422(self, tmp_path: Path) -> None:
        async with _launcher_client(tmp_path) as client:
            resp = await client.get(
                f"/jobs/{JOB_ID}", params={"workdir": "relative/path"}
            )
            assert resp.status_code == 422

    async def test_corrupt_exitcode_file_is_not_422(
        self, tmp_path: Path, workdir: Path
    ) -> None:
        """A launcher-side parse failure (a corrupt control file) is the
        launcher's own bug, not a bad request. It must not be misreported as
        422, the status reserved for a bad job id or a non-absolute workdir.
        """
        async with _launcher_client(
            tmp_path, sleep=0.1, raise_app_exceptions=False
        ) as client:
            await client.put(f"/jobs/{JOB_ID}", json={"workdir_path": str(workdir)})
            await _wait_for_exit(client, JOB_ID, workdir)

            exit_file = workdir / ".pypsa-app" / "runs" / JOB_ID / "exitcode"
            exit_file.write_text("not-an-int")

            resp = await client.get(f"/jobs/{JOB_ID}", params={"workdir": str(workdir)})
            assert resp.status_code != 422
            assert resp.status_code == 500


class TestTail:
    async def test_offset_continues_where_next_offset_left_off(
        self, tmp_path: Path, workdir: Path
    ) -> None:
        async with _launcher_client(
            tmp_path, lines=["line one", "line two", "line three"], sleep=0.3
        ) as client:
            await client.put(f"/jobs/{JOB_ID}", json={"workdir_path": str(workdir)})
            await _wait_for_exit(client, JOB_ID, workdir)

            first = await client.get(
                f"/jobs/{JOB_ID}/tail/console",
                params={"workdir": str(workdir), "offset": 0, "limit": 5},
            )
            assert first.status_code == 200
            first_data = first.json()

            second = await client.get(
                f"/jobs/{JOB_ID}/tail/console",
                params={
                    "workdir": str(workdir),
                    "offset": first_data["next_offset"],
                    "limit": 1 << 16,
                },
            )
            assert second.status_code == 200
            second_data = second.json()

            console_log = (
                workdir / ".pypsa-app" / "runs" / JOB_ID / "stdout.log"
            ).read_text()
            assert first_data["data"] + second_data["data"] == console_log

    async def test_events_empty_and_200_for_plugin_less_pixi(
        self, tmp_path: Path, workdir: Path
    ) -> None:
        async with _launcher_client(
            tmp_path, has_plugin=False, lines=["ran anyway"], sleep=0.1
        ) as client:
            await client.put(f"/jobs/{JOB_ID}", json={"workdir_path": str(workdir)})
            await _wait_for_exit(client, JOB_ID, workdir)

            resp = await client.get(
                f"/jobs/{JOB_ID}/tail/events",
                params={"workdir": str(workdir), "offset": 0, "limit": 1 << 16},
            )
            assert resp.status_code == 200
            assert resp.json()["data"] == ""

    async def test_negative_offset_is_422(self, tmp_path: Path, workdir: Path) -> None:
        async with _launcher_client(tmp_path, sleep=0.1) as client:
            await client.put(f"/jobs/{JOB_ID}", json={"workdir_path": str(workdir)})
            await _wait_for_exit(client, JOB_ID, workdir)

            resp = await client.get(
                f"/jobs/{JOB_ID}/tail/console",
                params={"workdir": str(workdir), "offset": -1, "limit": 1 << 16},
            )
            assert resp.status_code == 422

    async def test_negative_limit_is_422(self, tmp_path: Path, workdir: Path) -> None:
        async with _launcher_client(tmp_path, sleep=0.1) as client:
            await client.put(f"/jobs/{JOB_ID}", json={"workdir_path": str(workdir)})
            await _wait_for_exit(client, JOB_ID, workdir)

            resp = await client.get(
                f"/jobs/{JOB_ID}/tail/console",
                params={"workdir": str(workdir), "offset": 0, "limit": -1},
            )
            assert resp.status_code == 422


class TestCancel:
    async def test_cancel_returns_exited(self, tmp_path: Path, workdir: Path) -> None:
        async with _launcher_client(tmp_path, sleep=30.0) as client:
            create_resp = await client.put(
                f"/jobs/{JOB_ID}", json={"workdir_path": str(workdir)}
            )
            assert create_resp.json()["state"] == "running"

            resp = await client.post(
                f"/jobs/{JOB_ID}/cancel", params={"workdir": str(workdir)}
            )
            assert resp.status_code == 200
            assert resp.json()["state"] == "exited"


class TestDelete:
    async def test_delete_then_get_is_404(self, tmp_path: Path, workdir: Path) -> None:
        async with _launcher_client(tmp_path, sleep=0.1) as client:
            await client.put(f"/jobs/{JOB_ID}", json={"workdir_path": str(workdir)})
            await _wait_for_exit(client, JOB_ID, workdir)

            delete_resp = await client.delete(
                f"/jobs/{JOB_ID}", params={"workdir": str(workdir)}
            )
            assert delete_resp.status_code == 204

            get_resp = await client.get(
                f"/jobs/{JOB_ID}", params={"workdir": str(workdir)}
            )
            assert get_resp.status_code == 404


class TestHealth:
    async def test_ok_when_transport_reachable(self, tmp_path: Path) -> None:
        async with _launcher_client(tmp_path) as client:
            resp = await client.get("/health")
            assert resp.status_code == 200
            assert resp.json() == {
                "status": "ok",
                "transport": True,
                "runtime": "unsafe-process",
                "image_digest": None,
                "kvm_available": None,
                "vm_cpus": None,
                "vm_memory_mib": None,
                "max_vms": None,
                "host_memory_mib": None,
            }

    async def test_degraded_when_transport_probe_fails(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async def _fails(self: ProcessTransport) -> bool:
            return False

        monkeypatch.setattr(ProcessTransport, "probe", _fails)

        async with _launcher_client(tmp_path) as client:
            resp = await client.get("/health")
            assert resp.status_code == 503
            data = resp.json()
            assert data["status"] == "degraded"
            assert data["transport"] is False
            assert data["runtime"] == "unsafe-process"

    async def test_reports_disabled_runtime(self, tmp_path: Path) -> None:
        async with _launcher_client(tmp_path, local_runtime="disabled") as client:
            resp = await client.get("/health")
            assert resp.status_code == 200
            assert resp.json()["runtime"] == "disabled"


class TestLocalRunsDisabled:
    async def test_create_job_is_503_with_client_facing_detail(
        self, tmp_path: Path, workdir: Path
    ) -> None:
        async with _launcher_client(tmp_path, local_runtime="disabled") as client:
            resp = await client.put(
                f"/jobs/{JOB_ID}", json={"workdir_path": str(workdir)}
            )
            assert resp.status_code == 503
            assert resp.json()["detail"] == "Local runs are disabled on this launcher"


class TestLauncherBusy:
    async def test_create_job_is_503_with_client_facing_detail(
        self, tmp_path: Path, workdir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from snakedispatch.backend import LauncherBusyError, ShellBackend

        async def _raises_busy(self: ShellBackend, job_id: str, spec: object) -> None:
            raise LauncherBusyError

        monkeypatch.setattr(ShellBackend, "create", _raises_busy)

        async with _launcher_client(tmp_path) as client:
            resp = await client.put(
                f"/jobs/{JOB_ID}", json={"workdir_path": str(workdir)}
            )
            assert resp.status_code == 503
            assert resp.json()["detail"] == "All run VM slots on this launcher are busy"


class TestLifespan:
    async def test_builds_local_backend_from_a_yaml_config_file(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        config_path = tmp_path / "config.yaml"
        config_path.write_text("transport: process\npixi_path: pixi\n")
        monkeypatch.setenv(CONFIG_PATH_ENV_VAR, str(config_path))

        app = create_app(None)
        async with app.router.lifespan_context(app):
            assert isinstance(app.state.launcher._transport, ProcessTransport)


class TestOpenAPI:
    def test_lists_exactly_six_routes(self, tmp_path: Path) -> None:
        pixi_dir = tmp_path / "pixi_home"
        pixi_dir.mkdir()
        pixi = write_fake_pixi(pixi_dir)
        app = create_app(LauncherConfig(pixi_path=str(pixi)))

        schema = app.openapi()

        operation_count = sum(len(methods) for methods in schema["paths"].values())
        assert operation_count == 6
