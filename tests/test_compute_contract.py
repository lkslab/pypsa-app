"""Contract suite for `ComputeBackend`: identical assertions against both adapters.

Each test builds a fresh git checkout and a fake `pixi`
(`tests.runner.fakes.write_fake_pixi`), then drives the same
`ComputeBackend` surface through whichever adapter the `kind` fixture
parametrizes: `LocalComputeBackend` over a real in-process
`ShellBackend`/`ProcessTransport` (`local`), the same over an `ExecHostClient`
and the exec-host app on an ASGI transport (`http`, and `microvm` in the KVM
job), or `SlurmSshComputeBackend` over shimmed `ssh`/`rsync` binaries.
Anything that passes for one adapter and not the
other is a compliance gap in that adapter, not a test bug.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.services.runs.backends_file import SlurmSshBackendSpec
from pypsa_app.backend.services.runs.compute import ComputeError, JobNotFoundError
from pypsa_app.backend.services.runs.compute.local import LocalComputeBackend
from pypsa_app.backend.services.runs.compute.slurm_env import pixi_binary_path
from pypsa_app.backend.services.runs.compute.slurm_ssh import SlurmSshComputeBackend
from pypsa_app.backend.services.runs.compute.ssh import SshSession
from runner.backend import ShellBackend, build_backend
from runner.config import RunnerConfig
from runner.envstore import EnvStore
from runner.events import parse_events
from runner.models import JobCreate
from runner.percall.executor import LocalExecutor
from runner.percall.runtime import ProcessRuntime
from runner.pixi import PixiLayout
from runner.settings import VmSettings
from runner.transports.process import ProcessTransport
from tests.helpers.events import progress
from tests.helpers.exec_host_asgi import exec_host_over_asgi, exec_host_settings
from tests.helpers.git import git
from tests.helpers.slurm_shim import write_slurm_profile, write_slurm_shims
from tests.runner.fakes import write_fake_pixi

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from runner.models import JobStatusResponse

JOB_ID = "job-1"


def _init_git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    git("init", cwd=path)
    (path / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    (path / "pixi.lock").write_text("version: 6\n")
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
        pytest.param("microvm", marks=pytest.mark.kvm),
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


def _build_slurm_backend(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> ComputeBackend:
    shim_dir = write_slurm_shims(tmp_path / "shims")
    monkeypatch.setenv("PATH", f"{shim_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    write_slurm_profile(tmp_path / "xdg")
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
    )
    session = SshSession(spec, tmp_path / "ssh")
    return SlurmSshComputeBackend(spec, session)


def _microvm_shell(tmp_path: Path, pixi: Path, guest_image: str) -> ShellBackend:
    from runner.vmlifecycle import VmCap

    pixi_cache_dir = tmp_path / "pixi-cache"
    pixi_cache_dir.mkdir(exist_ok=True)
    config = RunnerConfig(
        local_runtime="microvm",
        pixi_path=str(pixi),
        cache_dir=str(tmp_path / "cache"),
        launch_timeout=60.0,
        max_vms=2,
        pixi=PixiLayout.from_legacy_cache(str(pixi_cache_dir)),
        vm=VmSettings(
            image=guest_image,
            run_cpus=1,
            run_memory_mib=1024,
        ),
    )
    assert config.pixi is not None
    envs = EnvStore(config.pixi, LocalExecutor(), config.pixi_path)
    return build_backend(config, VmCap(2, 0), envs)


@pytest.fixture
def make_backend(
    kind: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> Iterator[Callable[..., ComputeBackend]]:
    teardowns: list[Callable[[], None]] = []

    def _http_backend(shell: ShellBackend) -> ComputeBackend:
        """`LocalComputeBackend` over the exec-host app."""
        host = exec_host_over_asgi(
            shell,
            ProcessRuntime(),
            exec_host_settings(tmp_path),
        )
        # The client must run on the backend's loop, so enter the lifespan there.
        loop = asyncio.new_event_loop()
        client = loop.run_until_complete(host.__aenter__())
        backend = LocalComputeBackend(client)
        backend._loop.close()
        backend._loop = loop

        def _teardown() -> None:
            loop.run_until_complete(host.__aexit__(None, None, None))
            loop.close()

        teardowns.append(_teardown)
        return backend

    def _make(**pixi_kwargs: object) -> ComputeBackend:
        if kind == "slurm":
            pixi_dir = Path(pixi_binary_path(str(tmp_path / "remote"))).parent
            pixi_dir.mkdir(parents=True, exist_ok=True)
            write_fake_pixi(pixi_dir, **pixi_kwargs)
            return _build_slurm_backend(tmp_path, monkeypatch)
        if kind == "microvm":
            # The guest sees only the workdir, so the fake pixi lives inside it.
            pixi_dir = tmp_path / "workdir" / ".fake-bin"
            pixi_dir.mkdir(parents=True, exist_ok=True)
            pixi = write_fake_pixi(pixi_dir, **pixi_kwargs)
            shell = _microvm_shell(
                tmp_path, pixi, request.getfixturevalue("guest_image")
            )
            return _http_backend(shell)
        pixi_dir = tmp_path / "pixi_home"
        pixi_dir.mkdir(exist_ok=True)
        pixi = write_fake_pixi(pixi_dir, **pixi_kwargs)
        layout = PixiLayout.from_root(str(tmp_path / "pixi_store"))
        config = RunnerConfig(
            local_runtime="unsafe-process",
            pixi_path=str(pixi),
            launch_timeout=5.0,
            pixi=layout,
        )
        envs = EnvStore(layout, LocalExecutor(), config.pixi_path)
        shell = ShellBackend(ProcessTransport(), config, envs)
        if kind == "http":
            return _http_backend(shell)
        return LocalComputeBackend(shell)

    yield _make
    for teardown in reversed(teardowns):
        teardown()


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

    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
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

    first = backend.create(JOB_ID, spec, [])
    run_sh = workdir / ".pypsa-app" / "runs" / JOB_ID / "run.sh"
    mtime = run_sh.stat().st_mtime

    second = backend.create(JOB_ID, spec, [])

    assert second.job_id == first.job_id
    assert run_sh.stat().st_mtime == mtime


def test_events_tail_returns_the_fakes_lines_and_advances_offset(
    make_backend: Callable[..., ComputeBackend], workdir: Path
) -> None:
    backend = make_backend(events=[progress(1, 2)], sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    tail = backend.tail(JOB_ID, str(workdir), "events", 0)

    assert parse_events(tail.data) == [progress(1, 2)]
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
    status = backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    assert status.state == "running"

    result = backend.cancel(JOB_ID, str(workdir))

    assert result.state == "exited"
    assert result.exit_code is None


def test_delete_removes_the_control_directory(
    make_backend: Callable[..., ComputeBackend], workdir: Path
) -> None:
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    backend.delete(JOB_ID, str(workdir))

    assert not (workdir / ".pypsa-app" / "runs" / JOB_ID).exists()


def test_collect_returns_an_empty_result_after_a_clean_run(
    make_backend: Callable[..., ComputeBackend], workdir: Path
) -> None:
    """`LocalComputeBackend` already executes at the hub, so `collect` is a
    no-op for it. `SlurmSshComputeBackend` pulls for real but a freshly
    finished run has nothing on the hub to conflict with, so it comes back
    empty here too."""
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    result = backend.collect(JOB_ID, str(workdir), None)

    assert result.skipped_paths == []


def test_health_reports_the_backends_own_runtime(
    make_backend: Callable[..., ComputeBackend], kind: str
) -> None:
    backend = make_backend()

    health = backend.health()

    assert health is not None
    expected = {"slurm": "slurm", "microvm": "microvm"}.get(kind, "unsafe-process")
    assert health.runtime == expected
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
        backend.create("bad/job/id", JobCreate(workdir_path=str(workdir)), [])
    assert exc.value.status_code == 422


def test_create_while_a_sibling_run_is_still_running_reports_workdir_busy(
    make_backend: Callable[..., ComputeBackend], workdir: Path
) -> None:
    """runner's own `WorkdirBusyError` must surface its client-facing
    reason through either adapter, not just the HTTP one (`local.py`'s
    `_map_errors` used to leave it unmapped, escaping as an unexpected
    error)."""
    backend = make_backend(sleep=30.0)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])

    with pytest.raises(ComputeError) as exc:
        backend.create("job-2", JobCreate(workdir_path=str(workdir)), [])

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
    config = RunnerConfig(
        local_runtime="unsafe-process",
        pixi_path=str(pixi),
        launch_timeout=5.0,
    )
    backend = LocalComputeBackend(ShellBackend(ProcessTransport(), config))
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])

    with pytest.raises(ComputeError) as exc:
        backend.create("job-2", JobCreate(workdir_path=str(workdir)), [])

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
    config = RunnerConfig(
        local_runtime="unsafe-process",
        pixi_path=str(pixi),
        launch_timeout=5.0,
    )
    backend = LocalComputeBackend(ShellBackend(ProcessTransport(), config))
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])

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


def _execution_root(backend: ComputeBackend, workdir: Path) -> Path:
    """Where `read_workdir_tail` resolves: the mirror over ssh, else the workdir."""
    if isinstance(backend, SlurmSshComputeBackend):
        return Path(backend.mirror(str(workdir)))
    return workdir


def test_read_workdir_tail_returns_the_last_bytes_of_a_file(
    make_backend: Callable[..., ComputeBackend], workdir: Path
) -> None:
    backend = make_backend()
    root = _execution_root(backend, workdir)
    (root / "logs").mkdir(parents=True, exist_ok=True)
    (root / "logs" / "rule.log").write_text("0123456789\nTraceback: boom\n")

    assert (
        backend.read_workdir_tail(str(workdir), "logs/rule.log", 15)
        == ("\nTraceback: boom\n"[-15:])
    )
    assert backend.read_workdir_tail(str(workdir), "logs/rule.log", 4096) == (
        "0123456789\nTraceback: boom\n"
    )


def test_read_workdir_tail_relative_and_in_root_absolute_paths_agree(
    make_backend: Callable[..., ComputeBackend], workdir: Path
) -> None:
    backend = make_backend()
    root = _execution_root(backend, workdir)
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.log").write_text("hello")

    relative = backend.read_workdir_tail(str(workdir), "a.log", 100)
    absolute = backend.read_workdir_tail(str(workdir), str(root / "a.log"), 100)

    assert relative == absolute == "hello"


def test_read_workdir_tail_of_a_missing_file_is_none(
    make_backend: Callable[..., ComputeBackend], workdir: Path
) -> None:
    backend = make_backend()
    assert backend.read_workdir_tail(str(workdir), "nope.log", 100) is None


def test_read_workdir_tail_refuses_paths_leaving_the_root(
    make_backend: Callable[..., ComputeBackend], workdir: Path, tmp_path: Path
) -> None:
    backend = make_backend()
    root = _execution_root(backend, workdir)
    root.mkdir(parents=True, exist_ok=True)
    outside = root.parent / "secret.txt"
    outside.write_text("secret")

    assert backend.read_workdir_tail(str(workdir), "../secret.txt", 100) is None
    assert backend.read_workdir_tail(str(workdir), "a/../../secret.txt", 100) is None
    assert backend.read_workdir_tail(str(workdir), str(outside), 100) is None


def test_read_workdir_tail_of_a_directory_is_none(
    make_backend: Callable[..., ComputeBackend], workdir: Path
) -> None:
    backend = make_backend()
    root = _execution_root(backend, workdir)
    (root / "logs" / "dir.log").mkdir(parents=True, exist_ok=True)

    assert backend.read_workdir_tail(str(workdir), "logs/dir.log", 100) is None


def test_workdir_relative_maps_in_root_paths_and_refuses_others(
    make_backend: Callable[..., ComputeBackend], workdir: Path
) -> None:
    backend = make_backend()
    root = _execution_root(backend, workdir)

    assert backend.workdir_relative(str(workdir), "logs/a.log") == "logs/a.log"
    assert backend.workdir_relative(str(workdir), str(root / "logs/a.log")) == (
        "logs/a.log"
    )
    assert backend.workdir_relative(str(workdir), "../a.log") is None
    assert backend.workdir_relative(str(workdir), "/elsewhere/a.log") is None
