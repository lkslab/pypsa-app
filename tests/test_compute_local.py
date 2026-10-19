"""Unit tests for `LocalComputeBackend`: lazy start, config mapping, error mapping.

`test_compute_contract.py` already exercises `LocalComputeBackend` end to end
through a real `ProcessTransport`. These tests instead use a fake transport to
pin down behavior a contract test cannot see directly: how many times the
underlying shell's `start()` runs, and the exact mapping from `Settings` to
`RunnerConfig`.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from pypsa_app.backend.services.runs.compute import (
    TRANSIENT_STATUSES,
    ComputeBusyError,
    ComputeError,
)
from pypsa_app.backend.services.runs.compute import local as local_module
from pypsa_app.backend.services.runs.compute.local import (
    LocalComputeBackend,
    runner_config_from_settings,
)
from pypsa_app.backend.settings import Settings
from runner import control
from runner.backend import RunnerBusyError, ShellBackend
from runner.config import DEFAULT_SNAKEMAKE_ARGS, RunnerConfig
from runner.exechost.client import ExecHostClient
from runner.exechost.wire import ErrorBody
from runner.models import JobCreate
from runner.transport import CommandResult
from runner.vmhost import VmHostError, VmImageError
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
        self.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        self.responses["status --porcelain"] = CommandResult(0, "", "")

    async def start(self) -> None:
        self.start_calls += 1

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
) -> LocalComputeBackend:
    config = RunnerConfig(local_runtime=local_runtime)
    return LocalComputeBackend(ShellBackend(transport, config))


def test_first_create_starts_shell_once_later_calls_never_restart() -> None:
    transport = _RecordingTransport()
    backend = _backend(transport)

    backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR), [])
    assert transport.start_calls == 1

    backend.status(JOB_ID, WORKDIR)
    backend.tail(JOB_ID, WORKDIR, "console", 0)
    backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR), [])  # idempotent create

    assert transport.start_calls == 1


def test_runner_config_from_settings_maps_the_local_fields() -> None:
    settings = Settings(pixi_path="/usr/bin/pixi")

    config = runner_config_from_settings(settings)

    assert config.local_runtime == "unsafe-process"
    assert config.pixi_path == "/usr/bin/pixi"
    assert config.vm is None
    assert config.cache_dir is not None
    assert config.default_snakemake_args == DEFAULT_SNAKEMAKE_ARGS


def test_from_settings_builds_in_process_without_an_exec_host_url() -> None:
    backend = LocalComputeBackend.from_settings()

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
    monkeypatch.setattr(local_module, "settings", settings)

    backend = LocalComputeBackend.from_settings()

    assert isinstance(backend._shell, ExecHostClient)


def test_client_raised_runner_busy_error_surfaces_as_a_503_compute_error() -> None:
    """A full exec host answers 503 `RunnerBusyError`, giving `ComputeBusyError`."""

    def _busy(_request: httpx.Request) -> httpx.Response:
        body = ErrorBody(error="RunnerBusyError", detail="no free slot")
        return httpx.Response(503, content=body.model_dump_json())

    client = ExecHostClient(
        "http://exec-host:8000",
        "s" * 16,
        transport=httpx.MockTransport(_busy),
    )
    backend = LocalComputeBackend(client)
    backend._started = True  # skip the /health probe

    with pytest.raises(ComputeBusyError) as exc:
        backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR), [])

    assert exc.value.status_code == 503


def test_path_outside_root_surfaces_as_a_500_compute_error() -> None:
    def _refused(_request: httpx.Request) -> httpx.Response:
        body = ErrorBody(error="PathOutsideRootError", detail="outside the root")
        return httpx.Response(403, content=body.model_dump_json())

    client = ExecHostClient(
        "http://exec-host:8000", "s" * 16, transport=httpx.MockTransport(_refused)
    )
    backend = LocalComputeBackend(client)
    backend._started = True

    with pytest.raises(ComputeError) as exc:
        backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR), [])

    assert exc.value.status_code == 500


def test_unreachable_exec_host_surfaces_as_a_503_and_health_as_none() -> None:
    def _down(_request: httpx.Request) -> httpx.Response:
        msg = "refused"
        raise httpx.ConnectError(msg)

    client = ExecHostClient(
        "http://exec-host:8000", "s" * 16, transport=httpx.MockTransport(_down)
    )
    backend = LocalComputeBackend(client)

    with pytest.raises(ComputeError) as exc:
        backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR), [])

    assert exc.value.status_code == 503
    assert not isinstance(exc.value, ComputeBusyError)
    assert backend.health() is None


def test_runner_busy_error_surfaces_as_a_503_compute_error() -> None:
    transport = _AlwaysBusyTransport()
    transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
    transport.responses["status --porcelain"] = CommandResult(0, "", "")
    backend = _backend(transport)

    with pytest.raises(ComputeBusyError) as exc:
        backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR), [])

    assert exc.value.status_code == 503


def test_local_runs_disabled_error_surfaces_as_a_non_transient_compute_error() -> None:
    backend = _backend(FakeTransport(), local_runtime="disabled")

    with pytest.raises(ComputeError) as exc:
        backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR), [])

    assert exc.value.status_code not in TRANSIENT_STATUSES


def test_vm_host_error_on_lazy_start_surfaces_as_a_fixed_500() -> None:
    """The host's own preflight failure (no `/dev/kvm`, say) is a config
    refusal, not something a retry fixes, and its message names the failing
    check rather than anything client-facing."""
    backend = _backend(_HostBrokenTransport())

    with pytest.raises(ComputeError) as exc:
        backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR), [])

    assert exc.value.status_code not in TRANSIENT_STATUSES
    assert exc.value.status_code == 500
    assert exc.value.detail == "the worker host cannot run microVMs"


def test_vm_image_error_on_lazy_start_surfaces_as_a_transient_503() -> None:
    """Unlike `VmHostError`, a guest image reference can be a registry pull
    that fails transiently, so this maps to 503 rather than a permanent 500."""
    backend = _backend(_ImageBrokenTransport())

    with pytest.raises(ComputeError) as exc:
        backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR), [])

    assert exc.value.status_code in TRANSIENT_STATUSES
    assert exc.value.status_code == 503
    assert not isinstance(exc.value, ComputeBusyError)
    assert exc.value.detail == "the run VM guest image failed to load"


def test_read_workdir_tail_surfaces_a_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    backend = _backend(_RecordingTransport())
    (tmp_path / "a.log").write_text("x")

    def _denied(self: Path, *args: object, **kwargs: object) -> None:
        raise PermissionError

    monkeypatch.setattr(Path, "open", _denied)

    with pytest.raises(PermissionError):
        backend.read_workdir_tail(str(tmp_path), "a.log", 10)


def test_find_job_logs_matches_the_whole_id_under_both_log_dirs(
    tmp_path: Path,
) -> None:
    backend = _backend(_RecordingTransport())
    for rel in (
        "logs/slurm/smk-gas-run=a-5346061.out",
        "logs/slurm/smk-gas-run=b-15346061.out",
        "logs/slurm/smk-gas-run=c-5346061.err",
        ".snakemake/slurm_logs/rule_x/5346061.log",
        ".snakemake/slurm_logs/rule_x/5346062.log",
        "logs/other/5346061.txt",
    ):
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")

    assert backend.find_job_logs(str(tmp_path), "5346061") == [
        "logs/slurm/smk-gas-run=a-5346061.out",
        "logs/slurm/smk-gas-run=c-5346061.err",
        ".snakemake/slurm_logs/rule_x/5346061.log",
    ]


def test_find_job_logs_without_the_log_dirs_is_empty(tmp_path: Path) -> None:
    backend = _backend(_RecordingTransport())

    assert backend.find_job_logs(str(tmp_path), "1") == []


@pytest.mark.parametrize("jobid", ["", "5346061; rm -rf /", "*", "12_3_4", "a1"])
def test_find_job_logs_rejects_a_malformed_id(tmp_path: Path, jobid: str) -> None:
    backend = _backend(_RecordingTransport())
    (tmp_path / "logs/slurm").mkdir(parents=True)
    (tmp_path / "logs/slurm/x.out").write_text("x")

    assert backend.find_job_logs(str(tmp_path), jobid) == []
