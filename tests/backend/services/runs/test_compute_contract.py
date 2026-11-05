"""Contract suite for `ComputeBackend`: identical assertions against both adapters.

Each test builds a fresh git checkout and a fake `pixi`
(`tests.runner.fakes.write_fake_pixi`), then drives the same
`ComputeBackend` surface through whichever adapter the `kind` fixture
parametrizes: `ComputeAdapter` over a real in-process
`ShellBackend`/`ProcessTransport` (`local`), the same over an `ExecHostClient`
and the exec-host app on an ASGI transport (`http`, and `microvm` in the KVM
job), or `ComputeAdapter` over a `SlurmSshTransport` and shimmed `ssh`/`rsync` binaries.
Anything that passes for one adapter and not the
other is a compliance gap in that adapter, not a test bug.
"""

from __future__ import annotations

import asyncio
import os
import shutil
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.errors import ConflictError, NotFoundError, UnprocessableError
from pypsa_app.backend.services.runs.backends_file import SlurmSshBackendSpec
from pypsa_app.backend.services.runs.compute import slurm_transport
from pypsa_app.backend.services.runs.compute.adapter import (
    ComputeAdapter,
    slurm_backend,
)
from runner.backend import ShellBackend
from runner.calls.executor import LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.calls.runtime import ProcessRuntime
from runner.config import RunnerConfig
from runner.envstore import EnvStore
from runner.events import parse_events
from runner.exechost.settings import VmSettings
from runner.models import JobCreate
from runner.pixi import PixiLayout
from runner.transports.process import ProcessTransport
from runner.transports.slurm_ssh import SlurmSshTransport
from runner.vm import MicroVMTransport, VmCap, VmHost
from tests.helpers.events import progress
from tests.helpers.exec_host_asgi import exec_host_over_asgi, exec_host_settings
from tests.helpers.git import git
from tests.runner.fakes import write_fake_pixi
from tests.runner.slurm_shim import write_slurm_profile, write_slurm_shims

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    from pypsa_app.backend.services.runs.compute import ComputeBackend
    from runner.models import JobStatusResponse

JOB_ID = "job-1"
MICROVM_LAUNCH_TIMEOUT = 60.0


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
    return slurm_backend(slurm_transport(spec), spec)


async def _microvm_shell(tmp_path: Path, pixi: Path, guest_image: str) -> ShellBackend:
    """A shell over a started host, so the contract app builds no host of its own."""
    pixi_dir = tmp_path / "pixi-dir"
    pixi_dir.mkdir(exist_ok=True)
    config = RunnerConfig(
        local_runtime="microvm",
        pixi_path=str(pixi),
        cache_dir=str(tmp_path / "cache"),
        launch_timeout=MICROVM_LAUNCH_TIMEOUT,
        pixi=PixiLayout.from_root(str(pixi_dir)),
    )
    vm = VmSettings(
        image=guest_image,
        pixi_dir=str(pixi_dir),
        run_cpus=1,
        run_memory_mib=1024,
    )
    assert config.pixi is not None
    envs = EnvStore(
        config.pixi, LocalExecutor("pixi", WorkdirLocks()), config.pixi_path
    )
    host = VmHost(vm, VmCap(2, 0))
    await host.start()
    return ShellBackend(MicroVMTransport(config, host), config, envs)


@pytest.fixture
async def make_backend(
    kind: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> AsyncIterator[Callable[..., Awaitable[ComputeBackend]]]:
    teardowns: list[Callable[[], Awaitable[None]]] = []

    async def _http_backend(shell: ShellBackend) -> ComputeBackend:
        """`ComputeAdapter` over the exec-host app."""
        host = exec_host_over_asgi(
            shell,
            ProcessRuntime(),
            exec_host_settings(tmp_path),
        )
        # The client must run on the test's loop, so enter the lifespan there.
        client = await host.__aenter__()

        async def _teardown() -> None:
            await host.__aexit__(None, None, None)

        teardowns.append(_teardown)
        return ComputeAdapter(client)

    async def _make(**pixi_kwargs: object) -> ComputeBackend:
        if kind == "slurm":
            pixi_dir = tmp_path / "remote" / ".pixi" / "bin"
            pixi_dir.mkdir(parents=True, exist_ok=True)
            write_fake_pixi(pixi_dir, **pixi_kwargs)
            return _build_slurm_backend(tmp_path, monkeypatch)
        if kind == "microvm":
            # The guest sees only the workdir, so the fake pixi lives inside it.
            pixi_dir = tmp_path / "workdir" / ".fake-bin"
            pixi_dir.mkdir(parents=True, exist_ok=True)
            pixi = write_fake_pixi(pixi_dir, **pixi_kwargs)
            shell = await _microvm_shell(
                tmp_path, pixi, request.getfixturevalue("guest_image")
            )
            backend = await _http_backend(shell)

            async def _reap() -> None:
                # A detached run VM is released only when a status poll sees
                # the run exit, and its name is the job id every test shares,
                # so a run left behind is the next test's idempotent duplicate.
                try:
                    await backend.delete(JOB_ID, str(tmp_path / "workdir"))
                except NotFoundError:
                    pass

            teardowns.append(_reap)
            return backend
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
        envs = EnvStore(layout, LocalExecutor("pixi", WorkdirLocks()), config.pixi_path)
        shell = ShellBackend(ProcessTransport(10.0), config, envs)
        if kind == "http":
            return await _http_backend(shell)
        return ComputeAdapter(shell)

    yield _make
    for teardown in reversed(teardowns):
        await teardown()


@pytest.fixture
def wait_budget(kind: str) -> float:
    # `create` no longer waits for the pid file, so the poll after it
    # covers the guest boot.
    return MICROVM_LAUNCH_TIMEOUT if kind == "microvm" else 10.0


async def _wait_for_exit(
    backend: ComputeBackend, job_id: str, workdir: str, *, timeout_s: float
) -> JobStatusResponse:
    status = await backend.status(job_id, workdir)
    elapsed = 0.0
    while status.state != "exited" and elapsed < timeout_s:
        await asyncio.sleep(0.1)
        elapsed += 0.1
        status = await backend.status(job_id, workdir)
    assert status.state == "exited", f"job never exited in time: {status}"
    return status


async def _wait_for_running(
    backend: ComputeBackend, job_id: str, workdir: str, *, timeout_s: float
) -> None:
    status = await backend.status(job_id, workdir)
    elapsed = 0.0
    while status.state != "running" and elapsed < timeout_s:
        await asyncio.sleep(0.1)
        elapsed += 0.1
        status = await backend.status(job_id, workdir)
    assert status.state == "running", f"job never started in time: {status}"


async def test_create_then_status_reaches_exited_with_console_tail(
    make_backend: Callable[..., Awaitable[ComputeBackend]],
    workdir: Path,
    wait_budget: float,
) -> None:
    backend = await make_backend(lines=["line one", "line two"], sleep=0.2)

    await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    final = await _wait_for_exit(backend, JOB_ID, str(workdir), timeout_s=wait_budget)

    assert final.exit_code == 0
    tail = await backend.tail(JOB_ID, str(workdir), "console", 0)
    assert "line one" in tail.data
    assert "line two" in tail.data


async def test_create_is_idempotent_no_second_wrapper_spawn(
    make_backend: Callable[..., Awaitable[ComputeBackend]], workdir: Path
) -> None:
    backend = await make_backend(sleep=0.2)
    spec = JobCreate(workdir_path=str(workdir))

    first, first_created = await backend.create(JOB_ID, spec)
    run_sh = (
        await _execution_root(backend, workdir) / ".pypsa-app" / "runs" / JOB_ID
    ) / "run.sh"
    mtime = run_sh.stat().st_mtime

    second, second_created = await backend.create(JOB_ID, spec)

    assert (first_created, second_created) == (True, False)
    assert second.job_id == first.job_id
    assert run_sh.stat().st_mtime == mtime


async def test_events_tail_returns_the_fakes_lines_and_advances_offset(
    make_backend: Callable[..., Awaitable[ComputeBackend]],
    workdir: Path,
    wait_budget: float,
) -> None:
    backend = await make_backend(events=[progress(1, 2)], sleep=0.1)
    await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    await _wait_for_exit(backend, JOB_ID, str(workdir), timeout_s=wait_budget)

    tail = await backend.tail(JOB_ID, str(workdir), "events", 0)

    assert parse_events(tail.data) == [progress(1, 2)]
    assert tail.next_offset > 0


async def test_status_of_an_unknown_job_raises_job_not_found(
    make_backend: Callable[..., Awaitable[ComputeBackend]], workdir: Path
) -> None:
    backend = await make_backend()

    with pytest.raises(NotFoundError) as exc:
        await backend.status(JOB_ID, str(workdir))
    assert exc.value.status_code == 404


async def test_cancel_of_a_sleeping_job_ends_exited_with_no_exit_code(
    make_backend: Callable[..., Awaitable[ComputeBackend]],
    workdir: Path,
    wait_budget: float,
) -> None:
    backend = await make_backend(sleep=30.0)
    status, _ = await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    assert status.state in ("queued", "running")
    await _wait_for_running(backend, JOB_ID, str(workdir), timeout_s=wait_budget)

    result = await backend.cancel(JOB_ID, str(workdir))

    assert result.state == "exited"
    assert result.exit_code is None


async def test_delete_removes_the_control_directory(
    make_backend: Callable[..., Awaitable[ComputeBackend]],
    workdir: Path,
    wait_budget: float,
) -> None:
    backend = await make_backend(sleep=0.1)
    await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    await _wait_for_exit(backend, JOB_ID, str(workdir), timeout_s=wait_budget)

    await backend.delete(JOB_ID, str(workdir))

    assert not (workdir / ".pypsa-app" / "runs" / JOB_ID).exists()


async def test_collect_returns_an_empty_result_after_a_clean_run(
    make_backend: Callable[..., Awaitable[ComputeBackend]],
    workdir: Path,
    wait_budget: float,
) -> None:
    """`ComputeAdapter` already executes at the hub, so `collect` is a
    no-op for it. The slurm transport pulls for real but a freshly
    finished run has nothing on the hub to conflict with, so it comes back
    empty here too."""
    backend = await make_backend(sleep=0.1)
    await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    await _wait_for_exit(backend, JOB_ID, str(workdir), timeout_s=wait_budget)

    result = await backend.collect(JOB_ID, str(workdir), None)

    assert result.skipped_paths == []


async def test_health_reports_the_backends_own_runtime(
    make_backend: Callable[..., Awaitable[ComputeBackend]], kind: str
) -> None:
    backend = await make_backend()

    health = await backend.health()

    expected = {"slurm": "slurm", "microvm": "microvm"}.get(kind, "unsafe-process")
    assert health.runtime == expected
    assert health.transport is True


async def test_non_absolute_workdir_raises_422(
    make_backend: Callable[..., Awaitable[ComputeBackend]],
) -> None:
    backend = await make_backend()

    with pytest.raises(UnprocessableError):
        await backend.status(JOB_ID, "relative/path")


async def test_create_with_invalid_job_id_raises_422(
    make_backend: Callable[..., Awaitable[ComputeBackend]], workdir: Path
) -> None:
    backend = await make_backend()

    with pytest.raises(UnprocessableError):
        await backend.create("bad/job/id", JobCreate(workdir_path=str(workdir)))


async def test_create_while_a_sibling_run_is_still_running_reports_workdir_busy(
    make_backend: Callable[..., Awaitable[ComputeBackend]], workdir: Path
) -> None:
    """runner's own `WorkdirBusyError` must surface its client-facing
    reason through either adapter, not just the HTTP one (`local.py`'s
    `_map_errors` used to leave it unmapped, escaping as an unexpected
    error)."""
    backend = await make_backend(sleep=30.0)
    await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

    with pytest.raises(ConflictError) as exc:
        await backend.create("job-2", JobCreate(workdir_path=str(workdir)))

    assert "Another run is still active in this project" in str(exc.value)
    await backend.cancel(JOB_ID, str(workdir))


async def test_local_create_while_a_sibling_run_is_still_running_raises_409(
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
    backend = ComputeAdapter(ShellBackend(ProcessTransport(10.0), config))
    await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

    with pytest.raises(ConflictError) as exc:
        await backend.create("job-2", JobCreate(workdir_path=str(workdir)))

    assert exc.value.detail == "Another run is still active in this project"
    await backend.cancel(JOB_ID, str(workdir))


async def test_local_backend_survives_concurrent_calls(
    tmp_path: Path, workdir: Path
) -> None:
    """One `ComputeAdapter` is shared by every task in a process, so
    overlapping `status` and `health` calls must neither raise nor start the
    shell twice."""
    pixi_dir = tmp_path / "pixi_home"
    pixi_dir.mkdir()
    pixi = write_fake_pixi(pixi_dir, sleep=0.2)
    config = RunnerConfig(
        local_runtime="unsafe-process",
        pixi_path=str(pixi),
        launch_timeout=5.0,
    )
    backend = ComputeAdapter(ShellBackend(ProcessTransport(10.0), config))
    await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

    results = await asyncio.gather(
        *[
            call
            for _ in range(10)
            for call in (
                backend.status(JOB_ID, str(workdir)),
                backend.health(),
            )
        ],
        return_exceptions=True,
    )

    assert [r for r in results if isinstance(r, BaseException)] == []


async def _execution_root(backend: ComputeBackend, workdir: Path) -> Path:
    """Where `read_workdir_tail` resolves: the mirror over ssh, else the workdir."""
    mirror = getattr(backend, "_mirror", None)
    if isinstance(mirror, SlurmSshTransport):
        return Path(await mirror.mirror(str(workdir)))
    return workdir


async def test_read_workdir_tail_returns_the_last_bytes_of_a_file(
    make_backend: Callable[..., Awaitable[ComputeBackend]], workdir: Path
) -> None:
    backend = await make_backend()
    root = await _execution_root(backend, workdir)
    (root / "logs").mkdir(parents=True, exist_ok=True)
    (root / "logs" / "rule.log").write_text("0123456789\nTraceback: boom\n")

    assert (
        await backend.read_workdir_tail(str(workdir), "logs/rule.log", 15)
        == ("\nTraceback: boom\n"[-15:])
    )
    assert await backend.read_workdir_tail(str(workdir), "logs/rule.log", 4096) == (
        "0123456789\nTraceback: boom\n"
    )


async def test_read_workdir_tail_relative_and_in_root_absolute_paths_agree(
    make_backend: Callable[..., Awaitable[ComputeBackend]], workdir: Path
) -> None:
    backend = await make_backend()
    root = await _execution_root(backend, workdir)
    root.mkdir(parents=True, exist_ok=True)
    (root / "a.log").write_text("hello")

    relative = await backend.read_workdir_tail(str(workdir), "a.log", 100)
    absolute = await backend.read_workdir_tail(str(workdir), str(root / "a.log"), 100)

    assert relative == absolute == "hello"


async def test_read_workdir_tail_of_a_missing_file_is_none(
    make_backend: Callable[..., Awaitable[ComputeBackend]], workdir: Path
) -> None:
    backend = await make_backend()
    assert await backend.read_workdir_tail(str(workdir), "nope.log", 100) is None


async def test_read_workdir_tail_refuses_paths_leaving_the_root(
    make_backend: Callable[..., Awaitable[ComputeBackend]],
    workdir: Path,
    tmp_path: Path,
) -> None:
    backend = await make_backend()
    root = await _execution_root(backend, workdir)
    root.mkdir(parents=True, exist_ok=True)
    outside = root.parent / "secret.txt"
    outside.write_text("secret")

    assert await backend.read_workdir_tail(str(workdir), "../secret.txt", 100) is None
    assert (
        await backend.read_workdir_tail(str(workdir), "a/../../secret.txt", 100) is None
    )
    assert await backend.read_workdir_tail(str(workdir), str(outside), 100) is None


async def test_read_workdir_tail_of_a_directory_is_none(
    make_backend: Callable[..., Awaitable[ComputeBackend]], workdir: Path
) -> None:
    backend = await make_backend()
    root = await _execution_root(backend, workdir)
    (root / "logs" / "dir.log").mkdir(parents=True, exist_ok=True)

    assert await backend.read_workdir_tail(str(workdir), "logs/dir.log", 100) is None


async def test_workdir_relative_maps_in_root_paths_and_refuses_others(
    make_backend: Callable[..., Awaitable[ComputeBackend]], workdir: Path
) -> None:
    backend = await make_backend()
    root = await _execution_root(backend, workdir)

    assert await backend.workdir_relative(str(workdir), "logs/a.log") == "logs/a.log"
    assert await backend.workdir_relative(str(workdir), str(root / "logs/a.log")) == (
        "logs/a.log"
    )
    assert await backend.workdir_relative(str(workdir), "../a.log") is None
    assert await backend.workdir_relative(str(workdir), "/elsewhere/a.log") is None
