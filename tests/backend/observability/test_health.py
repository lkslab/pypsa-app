"""The deep health endpoint, one check per dependency rather than one blob.

`check_health` is driven with fake probes, no patching. `boot.install_health_probes`
is checked through the app builders, and `/health` over `TestClient` with the
probes swapped. Each concrete probe is tested beside its subject.
"""

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend import boot, liveness
from pypsa_app.backend.boot import WorkerProbe
from pypsa_app.backend.cache import CacheProbe
from pypsa_app.backend.database import DatabaseProbe, new_session
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import Instance
from pypsa_app.backend.observability import health as health_module
from pypsa_app.backend.observability.health import (
    SkippedProbe,
    unconfined,
    unhealthy,
)
from pypsa_app.backend.services.execution.local import (
    LocalExecutorProbe,
    build_local_exec,
)
from pypsa_app.backend.services.runs.exec_host import ExecHostHealthProbe
from pypsa_app.worker.tick import ReconcileProbe
from tests.support.app import build
from tests.support.app import build_authenticated as _build_authenticated
from tests.support.fakes.probe import FakeProbe
from tests.support.pixi import write_fake_pixi
from tests.support.settings import settings_override
from tests.support.worker import IdleWorker

EXEC_HOST_URL = "http://exec-host:8000"
PROBE_NAMES = [
    "database",
    "cache",
    "worker",
    "exec_host",
    "local_executor",
    "reconcile",
]


@pytest.fixture(autouse=True)
def _isolated_database(tmp_path: Path) -> None:
    """Point the database probe at a private sqlite file."""
    settings_override(data_dir=str(tmp_path))


def build_authenticated(**overrides: object) -> Any:
    """The server-mode build keeps the private sqlite file, not the postgres URL."""
    sqlite_url = settings_module.current().database_url
    return _build_authenticated(**({"database_url": sqlite_url} | overrides))


def _with_backend(tmp_path: Path, **overrides: object) -> Any:
    backends_path = tmp_path / "backends.yaml"
    backends_path.write_text(
        "backends:\n"
        "  - name: cluster\n"
        "    type: slurm-ssh\n"
        "    host: cluster.invalid\n"
        "    user: runner\n"
        "    key_path: /keys/id_ed25519\n"
        "    known_hosts: /keys/known_hosts\n"
        "    remote_root: /scratch/pypsa-app\n"
    )
    return build_authenticated(
        backends_file=str(backends_path),
        **overrides,
    )


async def _report(*probes: FakeProbe) -> health_module.HealthReport:
    return await health_module.check_health(probes, version="1.2.3", mode="server")


def _probe_names(app: Any) -> list[str]:
    return [probe.name for probe in app.state.health_probes]


# --- check_health ---------------------------------------------------------------


async def test_check_health_lists_checks_in_probe_order_and_echoes_version_mode() -> (
    None
):
    report = await _report(FakeProbe("zeta"), FakeProbe("alpha"), FakeProbe("middle"))

    assert list(report["checks"]) == ["zeta", "alpha", "middle"]
    assert report["version"] == "1.2.3"
    assert report["mode"] == "server"


async def test_check_health_all_healthy_is_healthy() -> None:
    report = await _report(FakeProbe("database"), FakeProbe("cache"))

    assert report["status"] == "healthy"


async def test_check_health_unhealthy_database_is_unhealthy() -> None:
    report = await _report(FakeProbe("database", unhealthy("down")), FakeProbe("cache"))

    assert report["status"] == "unhealthy"


async def test_check_health_other_unhealthy_is_degraded() -> None:
    report = await _report(
        FakeProbe("database"), FakeProbe("cache", unhealthy("redis"))
    )

    assert report["status"] == "degraded"


async def test_check_health_skipped_and_unconfined_do_not_degrade() -> None:
    report = await _report(
        FakeProbe("database"),
        SkippedProbe("worker"),  # type: ignore[arg-type]
        FakeProbe("exec_host", unconfined("unsafe-process")),
    )

    assert report["status"] == "healthy"
    assert report["checks"]["worker"] == {"status": "skipped", "detail": ""}


async def test_check_health_runs_probes_concurrently() -> None:
    delay = 0.3

    started = time.monotonic()
    await _report(
        FakeProbe("a", delay=delay),
        FakeProbe("b", delay=delay),
        FakeProbe("c", delay=delay),
    )
    elapsed = time.monotonic() - started

    assert elapsed < delay * 1.8, elapsed


async def test_check_health_probe_over_budget_is_unhealthy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(health_module, "PROBE_TIMEOUT", 0.05)

    report = await _report(FakeProbe("slow", delay=1.0))

    assert report["checks"]["slow"]["status"] == "unhealthy"
    assert "no answer within" in report["checks"]["slow"]["detail"]


async def test_check_health_raising_probe_is_unhealthy_with_its_message() -> None:
    report = await _report(FakeProbe("boom", error=RuntimeError("kaput")))

    assert report["checks"]["boom"] == {"status": "unhealthy", "detail": "kaput"}
    assert report["status"] == "degraded"


# --- /health ------------------------------------------------------------------


def test_health_route_answers_503_on_unhealthy_database() -> None:
    app = build()
    app.state.health_probes = [
        FakeProbe("database", unhealthy("connection refused")),
        FakeProbe("cache"),
    ]

    response = TestClient(app).get("/health")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "unhealthy"
    assert body["checks"]["database"]["status"] == "unhealthy"


def test_health_route_answers_200_degraded_otherwise() -> None:
    app = build()
    app.state.health_probes = [
        FakeProbe("database"),
        FakeProbe("cache", unhealthy("redis")),
    ]

    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "degraded"


# --- install_health_probes ------------------------------------------------------


def test_local_build_assembles_probes() -> None:
    app = build()

    probes = {probe.name: probe for probe in app.state.health_probes}
    assert _probe_names(app) == PROBE_NAMES
    assert isinstance(probes["database"], DatabaseProbe)
    assert isinstance(probes["cache"], CacheProbe)
    assert isinstance(probes["worker"], WorkerProbe)
    assert isinstance(probes["exec_host"], SkippedProbe)
    assert isinstance(probes["local_executor"], LocalExecutorProbe)
    assert isinstance(probes["reconcile"], ReconcileProbe)
    assert probes["worker"]._kinds == ("run", "task", "turn")


def test_server_build_skips_exec_host_local_executor_and_reconcile() -> None:
    app = build_authenticated()

    probes = {probe.name: probe for probe in app.state.health_probes}
    assert _probe_names(app) == PROBE_NAMES
    assert isinstance(probes["worker"], WorkerProbe)
    assert probes["worker"]._kinds == ("task", "turn")
    for name in ("exec_host", "local_executor", "reconcile"):
        assert isinstance(probes[name], SkippedProbe)
    assert app.state.worker is None


def test_server_build_with_backends_probes_worker(tmp_path: Path) -> None:
    app = _with_backend(tmp_path)

    probes = {probe.name: probe for probe in app.state.health_probes}
    assert isinstance(probes["worker"], WorkerProbe)
    assert probes["worker"]._kinds == ("run", "task", "turn")
    assert isinstance(probes["reconcile"], SkippedProbe)


def test_server_build_with_an_exec_host_probes_it() -> None:
    app = build_authenticated(
        exec_runtime="unsafe-process",
        exec_host_url=EXEC_HOST_URL,
        exec_host_secret="s" * 16,
    )

    probes = {probe.name: probe for probe in app.state.health_probes}
    assert isinstance(probes["exec_host"], ExecHostHealthProbe)
    assert probes["worker"]._kinds == ("run", "task", "turn")


def test_a_disabled_kind_is_not_demanded_of_the_workers() -> None:
    app = build_authenticated(worker_turns=0, worker_kinds="run,task,turn")

    assert {p.name: p for p in app.state.health_probes}["worker"]._kinds == ("task",)


def test_a_kind_outside_worker_kinds_is_not_demanded() -> None:
    app = build_authenticated(worker_kinds="task")

    assert {p.name: p for p in app.state.health_probes}["worker"]._kinds == ("task",)


# --- real probes, local smoke ---------------------------------------------------


class TestLocalSmoke:
    """Local mode, which has no postgres leg."""

    @pytest.fixture
    def settings_overrides(self, tmp_path: Path) -> dict[str, object]:
        return {"mode": "local", "pixi_path": str(write_fake_pixi(tmp_path))}

    def test_local_health_over_real_probes(self, engine_db) -> None:
        app = create_app(worker_factory=IdleWorker)

        with TestClient(app) as client:
            response = client.get("/health")

        assert response.status_code == 200
        body = response.json()
        assert body["mode"] == "local"
        checks = body["checks"]
        assert checks["database"] == {"status": "healthy", "detail": ""}
        assert checks["cache"] == {"status": "healthy", "detail": "memory"}
        assert "prefect" not in checks
        assert checks["worker"] == {"status": "healthy", "detail": "in-process"}
        assert checks["exec_host"] == {"status": "skipped", "detail": ""}
        assert checks["local_executor"] == {
            "status": "unconfined",
            "detail": "no sandbox",
        }
        assert checks["reconcile"]["status"] == "healthy"
        assert body["status"] == "healthy"


# --- LocalExecutorProbe ---------------------------------------------------------


async def test_local_executor_probe_reads_the_seam_at_check_time() -> None:
    seams: list[Any] = [build_local_exec(settings_override(mode="local"))]
    probe = LocalExecutorProbe(lambda: seams[0])

    assert await probe.check() == unconfined("no sandbox")
    seams[0] = build_local_exec(settings_override(mode="local"))
    assert await probe.check() == unconfined("no sandbox")


async def test_local_executor_probe_without_a_seam_fails_loudly() -> None:
    app = build()
    probe = LocalExecutorProbe(lambda: app.state.local_exec)

    with pytest.raises(AttributeError):
        await probe.check()


# --- WorkerProbe ----------------------------------------------------------------


async def test_local_worker_probe_follows_the_loop_task() -> None:
    stop = asyncio.Event()
    task = asyncio.create_task(stop.wait())
    running = WorkerProbe(local_task=lambda: task, kinds=("task",))

    assert (await running.check())["status"] == "healthy"

    stop.set()
    await task

    assert await running.check() == {
        "status": "unhealthy",
        "detail": "worker loop stopped",
    }
    assert (await WorkerProbe(local_task=lambda: None, kinds=("task",)).check())[
        "status"
    ] == "unhealthy"


async def test_local_worker_probe_reports_a_crashed_loop() -> None:
    async def crash() -> None:
        msg = "loop broke"
        raise RuntimeError(msg)

    task = asyncio.create_task(crash())
    await asyncio.gather(task, return_exceptions=True)

    check = await WorkerProbe(local_task=lambda: task, kinds=("task",)).check()

    assert check["status"] == "unhealthy"
    assert "loop broke" in check["detail"]
    assert "RuntimeError" in check["detail"]


async def test_server_worker_probe_needs_a_live_worker_per_kind(engine_db) -> None:
    build_authenticated()
    probe = WorkerProbe(local_task=lambda: None, kinds=("run", "task"))

    assert await probe.check() == {
        "status": "unhealthy",
        "detail": "no live worker serves run",
    }

    liveness.register(["task"])
    assert await probe.check() == {
        "status": "unhealthy",
        "detail": "no live worker serves run",
    }

    liveness.register(["run", "task"])
    assert await probe.check() == {"status": "healthy", "detail": "run,task"}
    assert (await WorkerProbe(local_task=lambda: None, kinds=("task",)).check())[
        "status"
    ] == "healthy"


async def test_server_instance_registers_without_kinds(engine_db) -> None:
    build_authenticated()
    heartbeat = boot._start_liveness(())
    try:
        with new_session() as db:
            row = db.get(Instance, liveness.current_instance_id())
            assert row is not None
            assert row.kinds == ","
            assert not liveness.live_worker_exists(db, "run")
    finally:
        await boot._stop_liveness(heartbeat)
