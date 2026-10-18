"""`ShellBackend` over `FakeTransport`, exercises its transport-agnostic paths.

Every scenario that needs to control exactly what a fake process does under
termination (stays alive through a liveness poll, dies at once) gets its own
tiny `FakeTransport` subclass local to this file, rather than teaching the
shared `FakeTransport` more tricks than the rest of the suite needs.
"""

from __future__ import annotations

import pytest

from runner import control
from runner.backend import (
    JobNotFoundError,
    LaunchError,
    LocalRunsDisabledError,
    RunnerBusyError,
    ShellBackend,
    WorkdirBusyError,
)
from runner.caching import storage_prefix_path
from runner.config import RunnerConfig
from runner.envstore import EnvRef
from runner.models import JobCreate
from runner.pixi import PixiLayout
from runner.plugin import plugin_files
from runner.settings import VmSettings
from runner.transport import CommandResult
from tests.runner.fakes import FakeTransport

WORKDIR = "/work/project"
JOB_ID = "job-1"
SIBLING_ID = "job-0"


def _config(**overrides: object) -> RunnerConfig:
    # Most of this file's scenarios exercise `create`/`cancel`/`delete`, which
    # need runs enabled; `TestLocalRunsDisabled` overrides `local_runtime`
    # back to the real default to exercise the refusal itself.
    overrides.setdefault("local_runtime", "unsafe-process")
    return RunnerConfig(**overrides)  # type: ignore[arg-type]


def _marker(job_id: str = JOB_ID) -> str:
    return str(control.control_file(WORKDIR, job_id, control.RUN_SCRIPT))


def _pid_path(job_id: str = JOB_ID) -> str:
    return str(control.control_file(WORKDIR, job_id, control.PID_FILE))


def _exit_path(job_id: str = JOB_ID) -> str:
    return str(control.control_file(WORKDIR, job_id, control.EXIT_FILE))


def _console_path() -> str:
    return str(control.control_file(WORKDIR, JOB_ID, control.CONSOLE_LOG))


class _RecordingTransport(FakeTransport):
    """Records each `run` call's `cwd`, and simulates the wrapper writing its
    own pid and going live the instant it is spawned, so `create` never has
    to poll.
    """

    def __init__(self) -> None:
        super().__init__()
        self.run_cwds: list[str | None] = []

    async def run(
        self,
        cmd: str,
        *,
        cwd: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 matches Transport.run's signature
    ) -> CommandResult:
        self.run_cwds.append(cwd)
        return await super().run(cmd, cwd=cwd, timeout=timeout)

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


class _FailsOnceSpawnTransport(_RecordingTransport):
    """`spawn_detached` raises once (a busy host, a boot failure, ...),
    then behaves like `_RecordingTransport` on every later call."""

    def __init__(self) -> None:
        super().__init__()
        self.spawn_attempts = 0

    async def spawn_detached(
        self,
        script: str,
        *,
        job_id: str,
        workdir: str,
        max_duration: float | None = None,
    ) -> None:
        self.spawn_attempts += 1
        if self.spawn_attempts == 1:
            raise RunnerBusyError
        await super().spawn_detached(
            script, job_id=job_id, workdir=workdir, max_duration=max_duration
        )


class _SlowToDieTransport(FakeTransport):
    """Never dies until a forced `terminate`, which kills it at once."""

    def __init__(self) -> None:
        super().__init__()
        self._dead = False

    async def is_alive(self, job_id: str, workdir: str) -> bool:
        return not self._dead

    async def terminate(
        self, job_id: str, workdir: str, *, force: bool = False
    ) -> bool:
        self.terminated.append((job_id, force))
        if force:
            self._dead = True
        return True


class _ExitsDuringLivenessProbeTransport(FakeTransport):
    """Simulates the wrapper writing the exit file and dying in the window
    between `status`'s first exit-file read and its liveness probe.
    """

    async def is_alive(self, job_id: str, workdir: str) -> bool:
        self.files[_exit_path(job_id)] = b"0"
        return await super().is_alive(job_id, workdir)


class _FixedEnvs:
    async def ensure_env(self, workdir: str) -> EnvRef:
        return EnvRef(hash="h", manifest_path="/store/h/pixi.toml")


class TestCreate:
    async def test_script_uses_the_store_manifest_when_there_is_a_store(self) -> None:
        transport = _RecordingTransport()
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        backend = ShellBackend(transport, _config(), _FixedEnvs())

        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        script = transport.files[_marker()].decode()
        assert "--manifest-path /store/h/pixi.toml --no-install" in script

    async def test_issues_git_commands_with_workdir_as_cwd(self) -> None:
        transport = _RecordingTransport()
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        backend = ShellBackend(transport, _config())

        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert transport.run_cwds == [WORKDIR, WORKDIR, WORKDIR]

    async def test_writes_the_three_control_files(self) -> None:
        transport = _RecordingTransport()
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        backend = ShellBackend(transport, _config())

        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        cdir = str(control.control_dir(WORKDIR, JOB_ID))
        expected = {
            f"{cdir}/{control.GIT_FILE}",
            *(f"{cdir}/{control.PLUGIN_DIR}/{relpath}" for relpath in plugin_files()),
            f"{cdir}/{control.RUN_SCRIPT}",
        }
        # `_RecordingTransport.spawn_detached` also drops a pid file, standing
        # in for the wrapper process actually starting. `create` itself only
        # ever writes the files above.
        assert set(transport.files) == {*expected, f"{cdir}/{control.PID_FILE}"}

    async def test_git_json_records_sha_and_dirty(self) -> None:
        transport = _RecordingTransport()
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(
            0, " M changed.py\n", ""
        )
        backend = ShellBackend(transport, _config())

        status, created = await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert created is True
        assert status.git_sha == "deadbeef"
        assert status.git_dirty is True

    async def test_second_create_is_idempotent(self) -> None:
        transport = _RecordingTransport()
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        backend = ShellBackend(transport, _config())
        spec = JobCreate(workdir_path=WORKDIR)
        await backend.create(JOB_ID, spec)
        transport.commands.clear()

        status, created = await backend.create(JOB_ID, spec)

        assert created is False
        assert transport.commands == []
        assert status.git_sha == "deadbeef"

    async def test_max_duration_seconds_reaches_the_transport(self) -> None:
        """The VM-level lifetime cap lives on `spec.max_duration_seconds`;
        `create` must forward it to `spawn_detached` or the cap is silently
        dead on every backend that acts on it (the microVM transport).
        """
        transport = _RecordingTransport()
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        backend = ShellBackend(transport, _config())
        spec = JobCreate(workdir_path=WORKDIR, max_duration_seconds=3600)

        await backend.create(JOB_ID, spec)

        [(_, _, _, max_duration)] = transport.spawned
        assert max_duration == 3600

    async def test_app_dir_configfile_is_staged_into_the_control_dir(self) -> None:
        """A run VM shadows `.pypsa-app` except the run's own control dir, so
        a configfile elsewhere under it is copied in and the copy is run."""
        transport = _RecordingTransport()
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        source = ".pypsa-app/sessions/s1/runs/1/config.yaml"
        transport.files[f"{WORKDIR}/{source}"] = b"fail: false\n"
        backend = ShellBackend(transport, _config())

        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR, configfile=source))

        staged = control.control_file(WORKDIR, JOB_ID, control.CONFIG_FILE)
        assert transport.files[str(staged)] == b"fail: false\n"
        script = transport.files[_marker()].decode()
        assert f"--configfile {staged.relative_to(WORKDIR)}" in script
        assert source not in script

    async def test_workflow_configfile_is_passed_through(self) -> None:
        transport = _RecordingTransport()
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        backend = ShellBackend(transport, _config())

        await backend.create(
            JOB_ID, JobCreate(workdir_path=WORKDIR, configfile="config/fail.yaml")
        )

        assert "--configfile config/fail.yaml" in transport.files[_marker()].decode()

    async def test_missing_app_dir_configfile_raises_launch_error(self) -> None:
        transport = _RecordingTransport()
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        backend = ShellBackend(transport, _config())

        with pytest.raises(LaunchError, match="configfile not found"):
            await backend.create(
                JOB_ID,
                JobCreate(workdir_path=WORKDIR, configfile=".pypsa-app/gone.yaml"),
            )

        assert transport.files == {}

    async def test_git_probe_failure_raises_launch_error(self) -> None:
        transport = _RecordingTransport()
        transport.responses["rev-parse HEAD"] = CommandResult(
            128, "", "fatal: ambiguous argument 'HEAD'"
        )
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        backend = ShellBackend(transport, _config())

        with pytest.raises(LaunchError):
            await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        # Nothing was written. An unborn-HEAD or lock-contended probe leaves
        # no half-launched control directory behind.
        assert transport.files == {}

    async def test_spawn_failure_removes_the_marker_so_a_retry_relaunches(
        self,
    ) -> None:
        """`run.sh` is written before `spawn_detached`, so a launch that
        never started (the microVM cap, a boot failure, ...) must not leave
        it behind. `create`'s own idempotency check at the top would
        otherwise see it on a retry, short-circuit to `status()`, and report
        `queued` forever with nothing ever launched.
        """
        transport = _FailsOnceSpawnTransport()
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        backend = ShellBackend(transport, _config())

        with pytest.raises(RunnerBusyError):
            await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        cdir = str(control.control_dir(WORKDIR, JOB_ID))
        assert not any(key.startswith(cdir) for key in transport.files)

        status, created = await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert created is True
        assert status.state == "running"
        assert transport.spawn_attempts == 2


class TestCreateWorkdirBusyGuard:
    async def test_raises_when_a_sibling_job_is_running(self) -> None:
        transport = _RecordingTransport()
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        transport.files[_marker(SIBLING_ID)] = b"#!/bin/bash\n"
        transport.files[_pid_path(SIBLING_ID)] = b"111"
        transport.alive_jobs.add(SIBLING_ID)
        backend = ShellBackend(transport, _config())

        with pytest.raises(WorkdirBusyError):
            await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        # Refused before ever touching git or writing this job's own files.
        assert transport.run_cwds == []
        assert _marker() not in transport.files

    async def test_proceeds_when_the_sibling_has_already_exited(self) -> None:
        transport = _RecordingTransport()
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        transport.files[_marker(SIBLING_ID)] = b"#!/bin/bash\n"
        transport.files[_exit_path(SIBLING_ID)] = b"0"
        backend = ShellBackend(transport, _config())

        status, created = await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert created is True
        assert status.job_id == JOB_ID


class TestStatus:
    async def test_maps_exitcode(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"3"
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert status.state == "exited"
        assert status.exit_code == 3
        assert transport.released == [JOB_ID]

    async def test_maps_live_job_to_running(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"555"
        transport.alive_jobs.add(JOB_ID)
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert status.state == "running"
        assert status.exit_code is None
        assert transport.released == []

    async def test_maps_absent_job_to_exited_without_exit_code(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"556"
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert status.state == "exited"
        assert status.exit_code is None
        assert transport.released == [JOB_ID]

    async def test_no_pid_or_exitcode_is_queued(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert status.state == "queued"
        assert transport.released == []

    async def test_missing_job_raises_not_found(self) -> None:
        backend = ShellBackend(FakeTransport(), _config())

        with pytest.raises(JobNotFoundError):
            await backend.status(JOB_ID, WORKDIR)

    async def test_exit_file_appearing_during_liveness_probe_is_not_missed(
        self,
    ) -> None:
        """The wrapper can write the exit file and die between the initial
        exit-file read and the liveness probe; `status` must re-read it
        rather than report `exited` with no exit code (read as a crash)."""
        transport = _ExitsDuringLivenessProbeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"777"
        # Not in alive_jobs. The liveness probe reports the job gone, racing
        # with the exit file that appears in that same call.
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert status.state == "exited"
        assert status.exit_code == 0


class TestTail:
    async def test_negative_limit_is_clamped_instead_of_reading_the_whole_file(
        self,
    ) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"0"
        transport.files[_console_path()] = b"line one\nline two\n"
        backend = ShellBackend(transport, _config())

        tail = await backend.tail(JOB_ID, WORKDIR, "console", 0, -1)

        assert tail.data == ""
        assert tail.next_offset == 0


class TestCancel:
    async def test_sends_soft_then_forced_terminate_after_the_liveness_poll(
        self,
    ) -> None:
        transport = _SlowToDieTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"999"
        backend = ShellBackend(transport, _config())

        result = await backend.cancel(JOB_ID, WORKDIR)

        assert (JOB_ID, False) in transport.terminated
        assert (JOB_ID, True) in transport.terminated
        assert result.state == "exited"

    async def test_is_a_no_op_once_already_exited(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"0"
        backend = ShellBackend(transport, _config())

        result = await backend.cancel(JOB_ID, WORKDIR)

        assert result.state == "exited"
        assert transport.terminated == []

    async def test_removes_the_storage_prefix_after_a_forced_kill(self) -> None:
        transport = _SlowToDieTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"999"
        cache_dir = "/cache"
        prefix = storage_prefix_path(cache_dir, JOB_ID)
        transport.files[f"{prefix}/incomplete.marker"] = b"x"
        backend = ShellBackend(transport, _config(cache_dir=cache_dir))

        await backend.cancel(JOB_ID, WORKDIR)

        assert not any(key.startswith(prefix) for key in transport.files)

    async def test_no_storage_prefix_removal_without_cache_dir(self) -> None:
        transport = _SlowToDieTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"999"
        backend = ShellBackend(transport, _config())

        # Must not raise even though there is no cache_dir to compute a
        # prefix from.
        await backend.cancel(JOB_ID, WORKDIR)


class TestDelete:
    async def test_cancels_a_running_job_first(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"123"
        transport.alive_jobs.add(JOB_ID)
        backend = ShellBackend(transport, _config())

        await backend.delete(JOB_ID, WORKDIR)

        assert (JOB_ID, False) in transport.terminated
        assert _marker() not in transport.files
        assert _pid_path() not in transport.files

    async def test_removes_only_the_control_dir(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"0"
        transport.files[f"{WORKDIR}/results/output.txt"] = b"kept"
        backend = ShellBackend(transport, _config())

        await backend.delete(JOB_ID, WORKDIR)

        assert _marker() not in transport.files
        assert f"{WORKDIR}/results/output.txt" in transport.files

    async def test_records_a_release(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"0"
        backend = ShellBackend(transport, _config())

        await backend.delete(JOB_ID, WORKDIR)

        assert JOB_ID in transport.released

    async def test_removes_the_storage_prefix(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"0"
        cache_dir = "/cache"
        prefix = storage_prefix_path(cache_dir, JOB_ID)
        transport.files[f"{prefix}/leftover"] = b"x"
        backend = ShellBackend(transport, _config(cache_dir=cache_dir))

        await backend.delete(JOB_ID, WORKDIR)

        assert not any(key.startswith(prefix) for key in transport.files)


class TestLocalRunsDisabled:
    async def test_create_raises_when_process_transport_is_disabled(self) -> None:
        transport = FakeTransport()
        backend = ShellBackend(transport, RunnerConfig(local_runtime="disabled"))

        with pytest.raises(LocalRunsDisabledError):
            await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert transport.files == {}


class TestHealth:
    async def test_reports_transport_and_runtime(self) -> None:
        transport = FakeTransport()
        backend = ShellBackend(
            transport,
            RunnerConfig(local_runtime="unsafe-process"),
        )

        result = await backend.health()

        assert result.status == "ok"
        assert result.transport is True
        assert result.runtime == "unsafe-process"
        assert result.image_digest is None
        assert result.kvm_available is None

    async def test_reports_disabled_runtime(self) -> None:
        transport = FakeTransport()
        backend = ShellBackend(transport, RunnerConfig(local_runtime="disabled"))

        result = await backend.health()

        assert result.runtime == "disabled"

    async def test_fills_image_digest_and_kvm_available_from_the_transport(
        self,
    ) -> None:
        transport = FakeTransport()
        transport.image_digest = "sha256:x"
        transport.kvm_available = True
        backend = ShellBackend(
            transport,
            RunnerConfig(local_runtime="unsafe-process"),
        )

        result = await backend.health()

        assert result.image_digest == "sha256:x"
        assert result.kvm_available is True
        # unsafe-process never reports VM sizing fields, even with a
        # transport that happens to carry image/kvm data.
        assert result.vm_cpus is None
        assert result.vm_memory_mib is None
        assert result.max_vms is None
        assert result.host_memory_mib is None

    async def test_microvm_runtime_fills_vm_sizing_fields(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("runner.backend.host_memory_mib", lambda: 65536)
        transport = FakeTransport()
        transport.image_digest = "sha256:x"
        transport.kvm_available = True
        backend = ShellBackend(
            transport,
            RunnerConfig(
                local_runtime="microvm",
                max_vms=2,
                pixi=PixiLayout.from_root("/data/pixi"),
                vm=VmSettings(
                    image="ghcr.io/example/runner:latest",
                    run_cpus=4,
                    run_memory_mib=8192,
                ),
            ),
        )

        result = await backend.health()

        assert result.image_digest == "sha256:x"
        assert result.kvm_available is True
        assert result.vm_cpus == 4
        assert result.vm_memory_mib == 8192
        assert result.max_vms == 2
        assert result.host_memory_mib == 65536


class TestStartAndStop:
    async def test_delegate_to_the_transport(self) -> None:
        calls: list[str] = []

        class _TrackingTransport(FakeTransport):
            async def start(self) -> None:
                calls.append("start")

            async def stop(self) -> None:
                calls.append("stop")

        backend = ShellBackend(_TrackingTransport(), _config())

        await backend.start()
        await backend.stop()

        assert calls == ["start", "stop"]
