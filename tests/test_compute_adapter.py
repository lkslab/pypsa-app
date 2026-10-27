"""Unit tests for `ComputeAdapter`: lazy start, config mapping, error mapping.

`test_compute_contract.py` already exercises `ComputeAdapter` end to end
through a real `ProcessTransport`. These tests instead use a fake transport to
pin down behavior a contract test cannot see directly: how many times the
underlying shell's `start()` runs, and the exact mapping from `Settings` to
`RunnerConfig`.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from pypsa_app.backend.errors import (
    NotFoundError,
    UnavailableError,
    UnprocessableError,
)
from pypsa_app.backend.models import BackendType, ComputeBackendRow
from pypsa_app.backend.services.runs.compute import (
    BackendBusyError,
    compute_backend_for,
)
from pypsa_app.backend.services.runs.compute import adapter as adapter_module
from pypsa_app.backend.services.runs.compute.adapter import (
    ComputeAdapter,
    runner_config_from_settings,
)
from pypsa_app.backend.settings import Settings
from runner import control
from runner.backend import ShellBackend
from runner.config import DEFAULT_SNAKEMAKE_ARGS, RunnerConfig
from runner.errors import (
    EnvBusyError,
    EnvInstallError,
    NoLockfileError,
    RunnerBusyError,
    TransportError,
    VmHostError,
    VmImageError,
)
from runner.exechost.client import ExecHostClient
from runner.exechost.wire import ErrorBody
from runner.models import JobCreate
from runner.transport import CommandResult
from runner.transports.slurm_ssh import ProfileError
from tests.runner.fakes import FakeTransport

WORKDIR = "/work/project"
JOB_ID = "job-1"

POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://localhost:6379/0"


class _RecordingTransport(FakeTransport):
    """A `FakeTransport` that counts `start()` calls and behaves like a
    freshly spawned run has gone live at once, mirroring the wrapper writing
    its own pid (see `tests/runner/test_backend_fake.py`).
    """

    def __init__(self) -> None:
        super().__init__()
        self.start_calls = 0
        self.stop_calls = 0
        self.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        self.responses["status --porcelain"] = CommandResult(0, "", "")

    async def start(self) -> None:
        self.start_calls += 1

    async def stop(self) -> None:
        self.stop_calls += 1

    async def spawn_detached(
        self,
        script: str,
        *,
        job_id: str,
        workdir: str,
        max_duration: float | None = None,
    ) -> None:
        await super().spawn_detached(
            script, job_id=job_id, workdir=workdir, max_duration=max_duration
        )
        pid_path = script.rsplit("/", 1)[0] + f"/{control.PID_FILE}"
        self.files[pid_path] = b"4242"
        self.alive_jobs.add(job_id)


class _FlakyStartTransport(_RecordingTransport):
    """The first `start()` fails the way an unreachable host does."""

    async def start(self) -> None:
        await super().start()
        if self.start_calls == 1:
            msg = "host unreachable"
            raise TransportError(msg)


class _AlwaysBusyTransport(FakeTransport):
    """Every launch attempt reports every run VM slot already held."""

    async def spawn_detached(
        self,
        script: str,
        *,
        job_id: str,
        workdir: str,
        max_duration: float | None = None,
    ) -> None:
        raise RunnerBusyError


class _HostBrokenTransport(FakeTransport):
    """The host itself refuses the microvm runtime (no `/dev/kvm`, say)."""

    async def start(self) -> None:
        raise VmHostError("no /dev/kvm on this host")


class _ImageBrokenTransport(FakeTransport):
    """The configured guest image will not load or boot."""

    async def start(self) -> None:
        raise VmImageError("guest image failed to boot-probe")


def _backend(
    transport: FakeTransport, local_runtime: str = "unsafe-process"
) -> ComputeAdapter:
    config = RunnerConfig(local_runtime=local_runtime)
    return ComputeAdapter(ShellBackend(transport, config))


async def test_first_create_starts_shell_once_later_calls_never_restart() -> None:
    transport = _RecordingTransport()
    backend = _backend(transport)

    await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))
    assert transport.start_calls == 1

    await backend.status(JOB_ID, WORKDIR)
    await backend.tail(JOB_ID, WORKDIR, "console", 0)
    await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))  # idempotent create

    assert transport.start_calls == 1


async def test_first_status_starts_shell_once() -> None:
    transport = _RecordingTransport()
    backend = _backend(transport)

    with pytest.raises(NotFoundError):
        await backend.status(JOB_ID, WORKDIR)
    with pytest.raises(NotFoundError):
        await backend.status(JOB_ID, WORKDIR)

    assert transport.start_calls == 1


async def test_concurrent_first_calls_start_the_shell_once() -> None:
    transport = _RecordingTransport()
    backend = _backend(transport)

    results = await asyncio.gather(
        *[backend.status(JOB_ID, WORKDIR) for _ in range(5)],
        return_exceptions=True,
    )

    assert all(isinstance(r, NotFoundError) for r in results)
    assert transport.start_calls == 1


async def test_stop_after_a_failed_start_closes_the_shell() -> None:
    transport = _FlakyStartTransport()
    backend = _backend(transport)
    with pytest.raises(UnavailableError):
        await backend.status(JOB_ID, WORKDIR)

    await backend.stop()

    assert transport.stop_calls == 1


async def test_stop_during_an_in_flight_start_leaves_the_shell_stopped() -> None:
    gate = asyncio.Event()

    class _SlowStart(_RecordingTransport):
        async def start(self) -> None:
            await gate.wait()
            await super().start()

    transport = _SlowStart()
    backend = _backend(transport)
    call = asyncio.ensure_future(backend.status(JOB_ID, WORKDIR))
    await asyncio.sleep(0)

    await backend.stop()
    gate.set()
    await asyncio.gather(call, return_exceptions=True)

    assert transport.stop_calls == 1
    assert transport.start_calls == 0


async def test_stop_after_a_verb_stops_the_shell_once() -> None:
    transport = _RecordingTransport()
    backend = _backend(transport)
    with pytest.raises(NotFoundError):
        await backend.status(JOB_ID, WORKDIR)

    await backend.stop()

    assert transport.stop_calls == 1


async def test_a_failed_start_is_retried_by_the_next_call() -> None:
    transport = _FlakyStartTransport()
    backend = _backend(transport)

    with pytest.raises(UnavailableError):
        await backend.status(JOB_ID, WORKDIR)
    with pytest.raises(NotFoundError):
        await backend.status(JOB_ID, WORKDIR)

    assert transport.start_calls == 2


def test_compute_backend_for_refuses_an_inactive_local_row() -> None:
    row = ComputeBackendRow(name="local", type=BackendType.LOCAL, is_active=False)

    with pytest.raises(UnavailableError) as exc:
        compute_backend_for(row)

    assert exc.value.status_code == 503
    assert exc.value.detail == "backend local is inactive"


def test_runner_config_from_settings_maps_the_local_fields() -> None:
    settings = Settings(pixi_path="/usr/bin/pixi")

    config = runner_config_from_settings(settings)

    assert config.local_runtime == "unsafe-process"
    assert config.pixi_path == "/usr/bin/pixi"
    assert not hasattr(config, "vm")
    assert config.cache_dir is not None
    assert config.default_snakemake_args == DEFAULT_SNAKEMAKE_ARGS


def test_from_settings_builds_in_process_without_an_exec_host_url() -> None:
    backend = ComputeAdapter.from_settings()

    assert isinstance(backend._shell, ShellBackend)


def test_from_settings_picks_the_client_when_the_exec_host_url_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(
        mode="server",
        database_url=POSTGRES_URL,
        redis_url=REDIS_URL,
        exec_runtime="unsafe-process",
        exec_host_url="http://exec-host:8000",
        exec_host_secret="s" * 16,
    )
    monkeypatch.setattr(adapter_module, "settings", settings)

    backend = ComputeAdapter.from_settings()

    assert isinstance(backend._shell, ExecHostClient)


async def test_client_raised_runner_busy_error_surfaces_as_a_503_compute_error() -> (
    None
):
    """A full exec host answers 503 `RunnerBusyError`, giving `BackendBusyError`."""

    def _busy(_request: httpx.Request) -> httpx.Response:
        body = ErrorBody(error="RunnerBusyError", detail="no free slot")
        return httpx.Response(503, content=body.model_dump_json())

    client = ExecHostClient(
        "http://exec-host:8000",
        "s" * 16,
        transport=httpx.MockTransport(_busy),
    )
    backend = ComputeAdapter(client)
    backend._started = True  # skip the /health probe

    with pytest.raises(BackendBusyError) as exc:
        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

    assert exc.value.detail


async def test_path_outside_root_surfaces_as_unavailable() -> None:
    def _refused(_request: httpx.Request) -> httpx.Response:
        body = ErrorBody(error="PathOutsideRootError", detail="outside the root")
        return httpx.Response(403, content=body.model_dump_json())

    client = ExecHostClient(
        "http://exec-host:8000", "s" * 16, transport=httpx.MockTransport(_refused)
    )
    backend = ComputeAdapter(client)
    backend._started = True

    with pytest.raises(UnavailableError):
        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))


async def test_unreachable_exec_host_surfaces_as_a_503_and_health_as_degraded() -> None:
    def _down(_request: httpx.Request) -> httpx.Response:
        msg = "refused"
        raise httpx.ConnectError(msg)

    client = ExecHostClient(
        "http://exec-host:8000", "s" * 16, transport=httpx.MockTransport(_down)
    )
    backend = ComputeAdapter(client)

    with pytest.raises(UnavailableError) as exc:
        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

    assert not isinstance(exc.value, BackendBusyError)
    health = await backend.health()
    assert health.status == "degraded"
    assert health.transport is False
    assert health.detail


async def test_runner_busy_error_surfaces_as_backend_busy() -> None:
    transport = _AlwaysBusyTransport()
    transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
    transport.responses["status --porcelain"] = CommandResult(0, "", "")
    backend = _backend(transport)

    with pytest.raises(BackendBusyError) as exc:
        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

    assert exc.value.detail


async def test_profile_error_surfaces_as_unprocessable_with_its_prose() -> None:
    class _NoProfile(FakeTransport):
        async def probe(self) -> str | None:
            return None

    backend = _backend(_NoProfile())

    async def _raise(workdir: str) -> None:
        raise ProfileError("profile 'x' not found")

    backend._shell.ensure_env = _raise  # type: ignore[method-assign]

    with pytest.raises(UnprocessableError) as exc:
        await backend.ensure_env(WORKDIR)

    assert exc.value.detail == "profile 'x' not found"


@pytest.mark.parametrize(
    "error",
    [
        EnvInstallError("pixi install --locked failed (exit 1)"),
        NoLockfileError("the workflow has no pixi.lock"),
    ],
    ids=["install", "no-lockfile"],
)
async def test_env_failures_surface_as_unprocessable_with_their_detail(
    error: Exception,
) -> None:
    """The run's reason carries the text and `launch` does not retry it."""

    class _Idle(FakeTransport):
        async def probe(self) -> str | None:
            return None

    backend = _backend(_Idle())
    calls = 0

    async def _raise(workdir: str) -> None:
        nonlocal calls
        calls += 1
        raise error

    backend._shell.ensure_env = _raise  # type: ignore[method-assign]

    with pytest.raises(UnprocessableError) as created:
        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))
    with pytest.raises(UnprocessableError) as ensured:
        await backend.ensure_env(WORKDIR)

    assert created.value.detail == str(error)
    assert ensured.value.detail == str(error)
    assert calls == 2


async def test_env_busy_surfaces_as_unavailable_so_launch_retries() -> None:
    class _Idle(FakeTransport):
        async def probe(self) -> str | None:
            return None

    backend = _backend(_Idle())

    async def _raise(workdir: str) -> None:
        msg = "another install of this environment did not finish in time"
        raise EnvBusyError(msg)

    backend._shell.ensure_env = _raise  # type: ignore[method-assign]

    with pytest.raises(UnavailableError):
        await backend.ensure_env(WORKDIR)


async def test_local_runs_disabled_error_surfaces_as_unavailable() -> None:
    backend = _backend(FakeTransport(), local_runtime="disabled")

    with pytest.raises(UnavailableError):
        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))


async def test_vm_host_error_on_lazy_start_surfaces_as_a_fixed_unavailable() -> None:
    """The host's own preflight failure (no `/dev/kvm`, say) is a config
    refusal, not something a retry fixes, and its message names the failing
    check rather than anything client-facing."""
    backend = _backend(_HostBrokenTransport())

    with pytest.raises(UnavailableError) as exc:
        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

    assert exc.value.detail == "the worker host cannot run microVMs"


async def test_vm_image_error_on_lazy_start_surfaces_as_unavailable() -> None:
    """Unlike `VmHostError`, a guest image reference can be a registry pull
    that fails transiently, so this keeps its own fixed detail."""
    backend = _backend(_ImageBrokenTransport())

    with pytest.raises(UnavailableError) as exc:
        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

    assert exc.value.detail == "the run VM guest image failed to load"


async def test_read_workdir_tail_surfaces_a_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _backend(_RecordingTransport())
    (tmp_path / "a.log").write_text("x")

    def _denied(self: Path, *args: object, **kwargs: object) -> None:
        raise PermissionError

    monkeypatch.setattr(Path, "open", _denied)

    with pytest.raises(PermissionError):
        await backend.read_workdir_tail(str(tmp_path), "a.log", 10)
