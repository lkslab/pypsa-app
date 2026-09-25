"""Contract suite for `ComputeBackend`: identical assertions against both adapters.

Each test builds a fresh git checkout and a fake `pixi`
(`tests.snakedispatch.fakes.write_fake_pixi`), then drives the same
`ComputeBackend` surface through whichever adapter the `kind` fixture
parametrizes: `LocalComputeBackend` over a real in-process
`ShellBackend`/`ProcessTransport`, or `HttpComputeBackend` over the launcher's
real FastAPI routes through `SyncASGITransport` (`tests/helpers/asgi.py`), no
socket in between. Anything that passes for one adapter and not the other is
a compliance gap in that adapter, not a test bug.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
from typing import TYPE_CHECKING

import httpx
import pytest

from pypsa_app.backend.services.runs.backends_file import SlurmSshBackendSpec
from pypsa_app.backend.services.runs.compute import ComputeError, JobNotFoundError
from pypsa_app.backend.services.runs.compute.http import HttpComputeBackend
from pypsa_app.backend.services.runs.compute.local import LocalComputeBackend
from pypsa_app.backend.services.runs.compute.slurm_ssh import SlurmSshComputeBackend
from pypsa_app.backend.services.runs.compute.ssh import SshSession
from snakedispatch.backend import ShellBackend, build_backend
from snakedispatch.config import LauncherConfig
from snakedispatch.main import create_app
from snakedispatch.models import JobCreate
from snakedispatch.transports.process import ProcessTransport
from tests.helpers.asgi import SyncASGITransport
from tests.helpers.git import git
from tests.helpers.slurm_shim import write_slurm_shims
from tests.snakedispatch.fakes import write_fake_pixi

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from snakedispatch.models import JobStatusResponse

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


@pytest.fixture(
    params=[
        "local",
        "http",
        pytest.param(
            "slurm",
            marks=pytest.mark.skipif(
                shutil.which("rsync") is None, reason="rsync is not installed"
            ),
        ),
    ]
)
def kind(request: pytest.FixtureRequest) -> str:
    return request.param


def _build_backend(kind: str, config: LauncherConfig) -> ComputeBackend:
    if kind == "local":
        return LocalComputeBackend(ShellBackend(ProcessTransport(), config))
    app = create_app(config)
    app.state.launcher = build_backend(config)
    client = httpx.Client(transport=SyncASGITransport(app), base_url="http://launcher")
    return HttpComputeBackend(client)


def _build_slurm_backend(
    tmp_path: Path, pixi: Path, monkeypatch: pytest.MonkeyPatch
) -> ComputeBackend:
    shim_dir = write_slurm_shims(tmp_path / "shims")
    monkeypatch.setenv("PATH", f"{shim_dir}:{os.environ['PATH']}")
    key_path = tmp_path / "id_ed25519"
    known_hosts = tmp_path / "known_hosts"
    key_path.touch()
    known_hosts.touch()
    spec = SlurmSshBackendSpec(
        name="cluster",
        type="slurm-ssh",
        host="cluster",
        user="u",
        key_path=str(key_path),
        known_hosts=str(known_hosts),
        remote_root=str(tmp_path / "remote"),
        pixi_path=str(pixi),
    )
    session = SshSession(spec, tmp_path / "ssh")
    return SlurmSshComputeBackend(spec, session)


@pytest.fixture
def make_backend(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Callable[..., ComputeBackend]:
    def _make(**pixi_kwargs: object) -> ComputeBackend:
        pixi_dir = tmp_path / "pixi_home"
        pixi_dir.mkdir(exist_ok=True)
        pixi = write_fake_pixi(pixi_dir, **pixi_kwargs)
        if kind == "slurm":
            return _build_slurm_backend(tmp_path, pixi, monkeypatch)
        config = LauncherConfig(
            local_runtime="unsafe-process",
            pixi_path=str(pixi),
            launch_timeout=5.0,
        )
        return _build_backend(kind, config)

    return _make


def _wait_for_exit(
    backend: ComputeBackend, job_id: str, workdir: str, *, timeout_s: float = 10.0
) -> JobStatusResponse:
    status = backend.status(job_id, workdir)
    elapsed = 0.0
    while status.state != "exited" and elapsed < timeout_s:
        time.sleep(0.1)
        elapsed += 0.1
        status = backend.status(job_id, workdir)
    assert status.state == "exited", f"job never exited in time: {status}"
    return status


def test_create_then_status_reaches_exited_with_console_tail(
    make_backend: Callable[..., ComputeBackend], workdir: Path
) -> None:
    backend = make_backend(lines=["line one", "line two"], sleep=0.2)

    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    final = _wait_for_exit(backend, JOB_ID, str(workdir))

    assert final.exit_code == 0
    tail = backend.tail(JOB_ID, str(workdir), "console", 0)
    assert "line one" in tail.data
    assert "line two" in tail.data


def test_create_is_idempotent_no_second_wrapper_spawn(
    make_backend: Callable[..., ComputeBackend], workdir: Path
) -> None:
    backend = make_backend(sleep=0.2)
    spec = JobCreate(workdir_path=str(workdir))

    first = backend.create(JOB_ID, spec)
    run_sh = workdir / ".pypsa-app" / "runs" / JOB_ID / "run.sh"
    mtime = run_sh.stat().st_mtime

    second = backend.create(JOB_ID, spec)

    assert second.job_id == first.job_id
    assert run_sh.stat().st_mtime == mtime


def test_events_tail_returns_the_fakes_lines_and_advances_offset(
    make_backend: Callable[..., ComputeBackend], workdir: Path
) -> None:
    backend = make_backend(
        events_lines=[json.dumps({"event": "workflow_started"})], sleep=0.1
    )
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    _wait_for_exit(backend, JOB_ID, str(workdir))

    tail = backend.tail(JOB_ID, str(workdir), "events", 0)

    assert "workflow_started" in tail.data
    assert tail.next_offset > 0


def test_status_of_an_unknown_job_raises_job_not_found(
    make_backend: Callable[..., ComputeBackend], workdir: Path
) -> None:
    backend = make_backend()

    with pytest.raises(JobNotFoundError) as exc:
        backend.status(JOB_ID, str(workdir))
    assert exc.value.status_code == 404


def test_cancel_of_a_sleeping_job_ends_exited_with_no_exit_code(
    make_backend: Callable[..., ComputeBackend], workdir: Path
) -> None:
    backend = make_backend(sleep=30.0)
    status = backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    assert status.state == "running"

    result = backend.cancel(JOB_ID, str(workdir))

    assert result.state == "exited"
    assert result.exit_code is None


def test_delete_removes_the_control_directory(
    make_backend: Callable[..., ComputeBackend], workdir: Path
) -> None:
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    _wait_for_exit(backend, JOB_ID, str(workdir))

    backend.delete(JOB_ID, str(workdir))

    assert not (workdir / ".pypsa-app" / "runs" / JOB_ID).exists()


def test_collect_returns_an_empty_result_after_a_clean_run(
    make_backend: Callable[..., ComputeBackend], workdir: Path
) -> None:
    """`LocalComputeBackend` and `HttpComputeBackend` already execute at the
    hub, so `collect` is a no-op for them; `SlurmSshComputeBackend` pulls for
    real but a freshly finished run has nothing on the hub to conflict with,
    so it comes back empty here too."""
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    _wait_for_exit(backend, JOB_ID, str(workdir))

    result = backend.collect(JOB_ID, str(workdir), None)

    assert result.skipped_paths == []


def test_health_reports_the_backends_own_runtime(
    make_backend: Callable[..., ComputeBackend], kind: str
) -> None:
    backend = make_backend()

    health = backend.health()

    assert health is not None
    assert health.runtime == ("slurm" if kind == "slurm" else "unsafe-process")
    assert health.transport is True


def test_non_absolute_workdir_raises_422(
    make_backend: Callable[..., ComputeBackend],
) -> None:
    backend = make_backend()

    with pytest.raises(ComputeError) as exc:
        backend.status(JOB_ID, "relative/path")
    assert exc.value.status_code == 422


def test_create_with_invalid_job_id_raises_422(
    make_backend: Callable[..., ComputeBackend], workdir: Path
) -> None:
    backend = make_backend()

    with pytest.raises(ComputeError) as exc:
        backend.create("bad/job/id", JobCreate(workdir_path=str(workdir)))
    assert exc.value.status_code == 422


def test_create_while_a_sibling_run_is_still_running_reports_workdir_busy(
    make_backend: Callable[..., ComputeBackend], workdir: Path
) -> None:
    """The launcher's own `WorkdirBusyError` must surface its client-facing
    reason through either adapter, not just the HTTP one (`local.py`'s
    `_map_errors` used to leave it unmapped, escaping as an unexpected
    error)."""
    backend = make_backend(sleep=30.0)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

    with pytest.raises(ComputeError) as exc:
        backend.create("job-2", JobCreate(workdir_path=str(workdir)))

    assert "Another run is still active in this project" in str(exc.value)
    backend.cancel(JOB_ID, str(workdir))


def test_local_create_while_a_sibling_run_is_still_running_raises_409(
    tmp_path: Path, workdir: Path
) -> None:
    """Local mode specifically, the mapping must be a client-facing 409, not
    an unmapped `RuntimeError` that a caller renders as "An unexpected error
    occurred"."""
    pixi_dir = tmp_path / "pixi_home"
    pixi_dir.mkdir()
    pixi = write_fake_pixi(pixi_dir, sleep=30.0)
    config = LauncherConfig(
        local_runtime="unsafe-process",
        pixi_path=str(pixi),
        launch_timeout=5.0,
    )
    backend = LocalComputeBackend(ShellBackend(ProcessTransport(), config))
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

    with pytest.raises(ComputeError) as exc:
        backend.create("job-2", JobCreate(workdir_path=str(workdir)))

    assert exc.value.status_code == 409
    assert exc.value.detail == "Another run is still active in this project"
    backend.cancel(JOB_ID, str(workdir))


def test_local_backend_serializes_concurrent_calls(
    tmp_path: Path, workdir: Path
) -> None:
    """One `LocalComputeBackend` is shared across every request in local mode
    (the registry hands out one instance), so two overlapping calls from
    FastAPI's threadpool must not crash. Unserialized, two threads calling
    `self._loop.run_until_complete(...)` on the same loop at once raise
    `RuntimeError` from asyncio itself.
    """
    pixi_dir = tmp_path / "pixi_home"
    pixi_dir.mkdir()
    pixi = write_fake_pixi(pixi_dir, sleep=0.2)
    config = LauncherConfig(
        local_runtime="unsafe-process",
        pixi_path=str(pixi),
        launch_timeout=5.0,
    )
    backend = LocalComputeBackend(ShellBackend(ProcessTransport(), config))
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

    errors: list[BaseException] = []

    def _hammer() -> None:
        try:
            for _ in range(20):
                backend.status(JOB_ID, str(workdir))
                backend.health()
        except BaseException as exc:  # noqa: BLE001 the test's own assertion is the report
            errors.append(exc)

    threads = [threading.Thread(target=_hammer) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
