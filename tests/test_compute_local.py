"""Unit tests for `LocalComputeBackend`: lazy start, config mapping, error mapping.

`test_compute_contract.py` already exercises `LocalComputeBackend` end to end
through a real `ProcessTransport`. These tests instead use a fake transport to
pin down behavior a contract test cannot see directly: how many times the
underlying shell's `start()` runs, and the exact mapping from `Settings` to
`RunnerConfig`.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from pypsa_app.backend.services.runs.compute import TRANSIENT_STATUSES, ComputeError
from pypsa_app.backend.services.runs.compute.local import (
    LocalComputeBackend,
    runner_config_from_settings,
)
from pypsa_app.backend.settings import Settings
from runner import control
from runner.backend import RunnerBusyError, ShellBackend
from runner.config import RunnerConfig
from runner.models import JobCreate
from runner.transport import CommandResult
from runner.vmhost import VmHostError
from runner.vmimage import VmImageError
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


def _set_microvm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """`runner_config_from_settings` builds `VmSettings()` straight from the
    process env, so the microvm fields it maps have to land there, not on a
    `Settings(...)` kwarg."""
    monkeypatch.setenv("VM_IMAGE", "ghcr.io/example/runner:latest")
    monkeypatch.setenv("VM_RUN_CPUS", "4")
    monkeypatch.setenv("VM_RUN_MEMORY_MIB", "8192")
    monkeypatch.setenv("VM_RUN_ROOTFS_MIB", "16384")
    monkeypatch.setenv("VM_WORKDIR_QUOTA_MIB", "102400")
    monkeypatch.setenv("VM_CACHE_QUOTA_MIB", "256000")
    monkeypatch.setenv("VM_PIXI_CACHE_DIR", "/data/pixi-cache")
    monkeypatch.setenv("VM_DOWNLOAD_CACHE_DIR", "/data/download-cache")


def _microvm_settings(**overrides: object) -> Settings:
    base: dict[str, object] = {
        "mode": "server",
        "database_url": POSTGRES_URL,
        "redis_url": REDIS_URL,
        "pixi_path": "/usr/bin/pixi",
        "run_runtime": "microvm",
        "run_vm_slots": 3,
    }
    base.update(overrides)
    return Settings(**base)


def test_first_create_starts_shell_once_later_calls_never_restart() -> None:
    transport = _RecordingTransport()
    backend = _backend(transport)

    backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR), [])
    assert transport.start_calls == 1

    backend.status(JOB_ID, WORKDIR)
    backend.tail(JOB_ID, WORKDIR, "console", 0)
    backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR), [])  # idempotent create

    assert transport.start_calls == 1


def test_runner_config_from_settings_maps_every_run_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_microvm_env(monkeypatch)
    settings = _microvm_settings()

    config = runner_config_from_settings(settings)

    assert config.local_runtime == "microvm"
    assert config.pixi_path == "/usr/bin/pixi"
    assert config.vm is not None
    assert config.vm.image == "ghcr.io/example/runner:latest"
    assert config.vm.run_cpus == 4
    assert config.vm.run_memory_mib == 8192
    assert config.vm.run_rootfs_mib == 16384
    assert config.vm.workdir_quota_mib == 102400
    assert config.vm.cache_quota_mib == 256000
    assert config.max_vms == settings.run_vm_slots == 3
    assert config.vm.pixi_cache_dir == "/data/pixi-cache"
    assert config.vm.download_cache_dir == "/data/download-cache"
    assert config.cache_dir is not None
    assert config.default_snakemake_args == ["--cores", "all", "--keep-going"]


def test_runner_config_from_settings_cache_dir_falls_back_when_vm_cache_dir_unset() -> (
    None
):
    settings = Settings()

    config = runner_config_from_settings(settings)

    assert config.cache_dir is not None


def test_runner_config_from_settings_cache_dir_prefers_vm_cache_dir(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("VM_CACHE_DIR", "/data/shared-cache")
    settings = Settings(mode="server", database_url=POSTGRES_URL, redis_url=REDIS_URL)

    config = runner_config_from_settings(settings)

    assert config.cache_dir == "/data/shared-cache"


def test_runner_config_from_settings_pins_local_mode_to_unsafe_process() -> None:
    settings = Settings()

    config = runner_config_from_settings(settings)

    assert settings.is_local is True
    assert config.local_runtime == "unsafe-process"
    assert config.default_snakemake_args == ["--cores", "all", "--keep-going"]


def test_runner_busy_error_surfaces_as_a_503_compute_error() -> None:
    transport = _AlwaysBusyTransport()
    transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
    transport.responses["status --porcelain"] = CommandResult(0, "", "")
    backend = _backend(transport)

    with pytest.raises(ComputeError) as exc:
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
