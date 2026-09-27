"""Unit tests for `LocalComputeBackend`: lazy start, config mapping, error mapping.

`test_compute_contract.py` already exercises `LocalComputeBackend` end to end
through a real `ProcessTransport`. These tests instead use a fake transport to
pin down behavior a contract test cannot see directly: how many times the
underlying shell's `start()` runs, and the exact mapping from `Settings` to
`LauncherConfig`.
"""

from __future__ import annotations

import pytest

from pypsa_app.backend.services.runs.compute import TRANSIENT_STATUSES, ComputeError
from pypsa_app.backend.services.runs.compute.local import (
    LocalComputeBackend,
    launcher_config_from_settings,
)
from pypsa_app.backend.settings import Settings
from snakedispatch import control
from snakedispatch.backend import LauncherBusyError, ShellBackend
from snakedispatch.config import LauncherConfig
from snakedispatch.models import JobCreate
from snakedispatch.transport import CommandResult
from snakedispatch.vmhost import VmHostError
from snakedispatch.vmimage import VmImageError
from tests.snakedispatch.fakes import FakeTransport

WORKDIR = "/work/project"
JOB_ID = "job-1"

POSTGRES_URL = "postgresql+psycopg2://u:p@localhost:5432/db"
REDIS_URL = "redis://localhost:6379/0"


class _RecordingTransport(FakeTransport):
    """A `FakeTransport` that counts `start()` calls and behaves like a
    freshly spawned run has gone live at once, mirroring the wrapper writing
    its own pid (see `tests/snakedispatch/test_backend_fake.py`).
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
        raise LauncherBusyError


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
    config = LauncherConfig(local_runtime=local_runtime)
    return LocalComputeBackend(ShellBackend(transport, config))


def _microvm_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "mode": "server",
        "database_url": POSTGRES_URL,
        "redis_url": REDIS_URL,
        "pixi_path": "/usr/bin/pixi",
        "run_runtime": "microvm",
        "run_vm_image": "ghcr.io/example/runner:latest",
        "run_vm_cpus": 4,
        "run_vm_memory_mib": 8192,
        "run_vm_rootfs_mib": 16384,
        "run_workdir_quota_mib": 102400,
        "run_cache_quota_mib": 256000,
        "run_vm_slots": 3,
        "run_pixi_cache_dir": "/data/pixi-cache",
        "run_download_cache_dir": "/data/download-cache",
    }
    base.update(overrides)
    return Settings(**base)


def test_first_create_starts_shell_once_later_calls_never_restart() -> None:
    transport = _RecordingTransport()
    backend = _backend(transport)

    backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))
    assert transport.start_calls == 1

    backend.status(JOB_ID, WORKDIR)
    backend.tail(JOB_ID, WORKDIR, "console", 0)
    backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))  # idempotent create

    assert transport.start_calls == 1


def test_launcher_config_from_settings_maps_every_run_field() -> None:
    settings = _microvm_settings()

    config = launcher_config_from_settings(settings)

    assert config.local_runtime == "microvm"
    assert config.pixi_path == "/usr/bin/pixi"
    assert config.image == "ghcr.io/example/runner:latest"
    assert config.vm_cpus == 4
    assert config.vm_memory_mib == 8192
    assert config.vm_rootfs_mib == 16384
    assert config.workdir_quota_mib == 102400
    assert config.cache_quota_mib == 256000
    assert config.max_vms == settings.run_vm_slots == 3
    assert config.pixi_cache_dir == "/data/pixi-cache"
    assert config.download_cache_dir == "/data/download-cache"
    assert config.cache_dir is not None
    assert config.default_snakemake_args == ["--cores", "all", "--keep-going"]


def test_launcher_config_from_settings_pins_local_mode_to_unsafe_process() -> None:
    settings = Settings()

    config = launcher_config_from_settings(settings)

    assert settings.is_local is True
    assert config.local_runtime == "unsafe-process"
    assert config.default_snakemake_args == ["--cores", "all", "--keep-going"]


def test_launcher_busy_error_surfaces_as_a_503_compute_error() -> None:
    transport = _AlwaysBusyTransport()
    transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
    transport.responses["status --porcelain"] = CommandResult(0, "", "")
    backend = _backend(transport)

    with pytest.raises(ComputeError) as exc:
        backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

    assert exc.value.status_code == 503


def test_local_runs_disabled_error_surfaces_as_a_non_transient_compute_error() -> None:
    backend = _backend(FakeTransport(), local_runtime="disabled")

    with pytest.raises(ComputeError) as exc:
        backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

    assert exc.value.status_code not in TRANSIENT_STATUSES


def test_vm_host_error_on_lazy_start_surfaces_as_a_fixed_500() -> None:
    """The host's own preflight failure (no `/dev/kvm`, say) is a config
    refusal, not something a retry fixes, and its message names the failing
    check rather than anything client-facing."""
    backend = _backend(_HostBrokenTransport())

    with pytest.raises(ComputeError) as exc:
        backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

    assert exc.value.status_code not in TRANSIENT_STATUSES
    assert exc.value.status_code == 500
    assert exc.value.detail == "the worker host cannot run microVMs"


def test_vm_image_error_on_lazy_start_surfaces_as_a_transient_503() -> None:
    """Unlike `VmHostError`, a guest image reference can be a registry pull
    that fails transiently, so this maps to 503 rather than a permanent 500."""
    backend = _backend(_ImageBrokenTransport())

    with pytest.raises(ComputeError) as exc:
        backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

    assert exc.value.status_code in TRANSIENT_STATUSES
    assert exc.value.status_code == 503
    assert exc.value.detail == "the run VM guest image failed to load"
