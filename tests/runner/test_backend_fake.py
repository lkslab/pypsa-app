"""`ShellBackend` over `FakeTransport`, exercises its transport-agnostic paths.

Every scenario that needs to control exactly what a fake process does under
termination (stays alive through a liveness poll, dies at once) gets its own
tiny `FakeTransport` subclass local to this file, rather than teaching the
shared `FakeTransport` more tricks than the rest of the suite needs.
"""

from __future__ import annotations

import asyncio
import logging

import pytest

from runner import control
from runner.backend import ShellBackend, _dump_git, _parse_git, build_backend
from runner.config import RunnerConfig
from runner.envstore import EnvRef
from runner.errors import (
    JobNotFoundError,
    LaunchError,
    LocalRunsDisabledError,
    RunnerBusyError,
    TransportError,
    WorkdirBusyError,
)
from runner.models import JobCreate
from runner.pixi import PixiLayout
from runner.plugin import LOGGER_PACKAGE, STORAGE_PACKAGE, plugin_files
from runner.runstate import (
    HEARTBEAT_STALE,
    REASON_NEVER_STARTED,
    REASON_UNREADABLE_EXIT,
)
from runner.sitetier import storage_prefix_path
from runner.transport import CommandResult, VmHealth
from tests.support.fakes.transport import FakeTransport
from tests.support.timing import FakeClock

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


def _heartbeat_path(job_id: str = JOB_ID) -> str:
    return str(control.control_file(WORKDIR, job_id, control.HEARTBEAT_FILE))


def _cancelled_path(job_id: str = JOB_ID) -> str:
    return str(control.control_file(WORKDIR, job_id, control.CANCELLED_FILE))


def _git_path(job_id: str = JOB_ID) -> str:
    return str(control.control_file(WORKDIR, job_id, control.GIT_FILE))


def _reason_path(job_id: str = JOB_ID) -> str:
    return str(control.control_file(WORKDIR, job_id, control.REASON_FILE))


def _console_path() -> str:
    return str(control.control_file(WORKDIR, JOB_ID, control.CONSOLE_LOG))


class _Recording(FakeTransport):
    """Records the status-derivation probes as `(method, path-or-job_id)`."""

    def __init__(self, **kwargs: bool) -> None:
        super().__init__(**kwargs)
        self.calls: list[tuple[str, str]] = []

    async def read_range(self, path: str, offset: int, limit: int) -> bytes:
        self.calls.append(("read_range", path))
        return await super().read_range(path, offset, limit)

    async def file_size(self, path: str) -> int | None:
        self.calls.append(("file_size", path))
        return await super().file_size(path)

    async def age(self, path: str) -> float | None:
        self.calls.append(("age", path))
        return await super().age(path)

    async def is_alive(self, job_id: str, workdir: str) -> bool:
        self.calls.append(("is_alive", job_id))
        return await super().is_alive(job_id, workdir)

    async def release(self, job_id: str, workdir: str) -> None:
        self.calls.append(("release", job_id))
        await super().release(job_id, workdir)


class _FailsOnceSpawnTransport(FakeTransport):
    """`spawn_detached` raises once (a busy host, a boot failure, ...),
    then goes live like `FakeTransport(live_on_spawn=True)` on every later call."""

    def __init__(self) -> None:
        super().__init__(live_on_spawn=True)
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


class _FailsOnceWriteTransport(FakeTransport):
    """The first `write_file` that `matches` raises `LaunchError`, then
    writes go through, so a retried `create` can relaunch."""

    def __init__(self, *, private: bool = False, marker: bool = False) -> None:
        super().__init__(live_on_spawn=True)
        self._private = private
        self._marker = marker
        self.failed = False

    def _matches(self, path: str, *, private: bool) -> bool:
        if self._private:
            return private
        return path == _marker()

    async def write_file(
        self,
        path: str,
        content: str,
        *,
        executable: bool = False,
        private: bool = False,
    ) -> None:
        if not self.failed and self._matches(path, private=private):
            self.failed = True
            raise LaunchError("write boom")
        await super().write_file(path, content, executable=executable, private=private)


class _CleanupFailsTransport(_FailsOnceWriteTransport):
    """The marker write fails, and so does the cleanup after it."""

    def __init__(self) -> None:
        super().__init__(marker=True)

    async def remove_tree(self, path: str) -> None:
        raise TransportError("transport gone")


class _HangsOnMarkerTransport(FakeTransport):
    """The marker write never completes; `reached` is set once it is pending."""

    def __init__(self) -> None:
        super().__init__(live_on_spawn=True)
        self.reached = asyncio.Event()

    async def write_file(
        self,
        path: str,
        content: str,
        *,
        executable: bool = False,
        private: bool = False,
    ) -> None:
        if path == _marker():
            self.reached.set()
            await asyncio.Event().wait()
        await super().write_file(path, content, executable=executable, private=private)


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


class _CountingSlowToDieTransport(_SlowToDieTransport):
    """Counts liveness probes made after the first soft `terminate`, and
    advances `clock` by `probe_cost` on each of them."""

    def __init__(self, clock: FakeClock, probe_cost: float = 0.0) -> None:
        super().__init__()
        self.clock = clock
        self.probe_cost = probe_cost
        self.probes = 0
        self.soft_at: float | None = None
        self.forced_at: float | None = None
        self.probes_before_force: int | None = None

    async def is_alive(self, job_id: str, workdir: str) -> bool:
        if self.soft_at is not None:
            self.probes += 1
            self.clock.now += self.probe_cost
        return await super().is_alive(job_id, workdir)

    async def terminate(
        self, job_id: str, workdir: str, *, force: bool = False
    ) -> bool:
        if force:
            self.forced_at = self.clock.now
            self.probes_before_force = self.probes
        elif self.soft_at is None:
            self.soft_at = self.clock.now
        return await super().terminate(job_id, workdir, force=force)


class _FixedEnvs:
    async def ensure_env(self, workdir: str) -> EnvRef:
        return EnvRef(hash="h", manifest_path="/store/h/pixi.toml")


class _FailingEnvs:
    async def ensure_env(self, workdir: str) -> EnvRef:
        raise LaunchError("env boom")


def _git_ok(transport: FakeTransport) -> FakeTransport:
    transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
    transport.responses["status --porcelain"] = CommandResult(0, "", "")
    return transport


def _control_files(transport: FakeTransport) -> list[str]:
    cdir = str(control.control_dir(WORKDIR, JOB_ID))
    return [key for key in transport.files if key.startswith(cdir)]


class TestCreate:
    async def test_script_uses_the_store_manifest_when_there_is_a_store(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        backend = ShellBackend(transport, _config(), _FixedEnvs())

        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        script = transport.files[_marker()].decode()
        assert "--manifest-path /store/h/pixi.toml --no-install" in script

    async def test_issues_git_commands_with_workdir_as_cwd(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        backend = ShellBackend(transport, _config())

        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert transport.run_cwds == [WORKDIR, WORKDIR, WORKDIR]

    async def test_git_probes_carry_the_hardening(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        backend = ShellBackend(transport, _config())

        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        probes = [c for c in transport.commands if " git " in f" {c}"]
        assert len(probes) == 3
        assert all("credential.helper" in c for c in probes)

    async def test_writes_the_three_control_files(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        backend = ShellBackend(transport, _config())

        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        cdir = str(control.control_dir(WORKDIR, JOB_ID))
        expected = {
            f"{cdir}/{control.GIT_FILE}",
            *(
                f"{cdir}/{subdir}/{relpath}"
                for package, subdir in (
                    (LOGGER_PACKAGE, control.PLUGIN_DIR),
                    (STORAGE_PACKAGE, control.STORAGE_PLUGIN_DIR),
                )
                for relpath in plugin_files(package)
            ),
            f"{cdir}/{control.RUN_SCRIPT}",
        }
        # `live_on_spawn` also drops a pid file and a heartbeat, `create` writes only the files above.
        assert set(transport.files) == {
            *expected,
            f"{cdir}/{control.PID_FILE}",
            f"{cdir}/{control.HEARTBEAT_FILE}",
        }

    async def test_git_json_records_sha_and_dirty(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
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
        transport = FakeTransport(live_on_spawn=True)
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
        transport = FakeTransport(live_on_spawn=True)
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
        transport = FakeTransport(live_on_spawn=True)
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
        transport = FakeTransport(live_on_spawn=True)
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        backend = ShellBackend(transport, _config())

        await backend.create(
            JOB_ID, JobCreate(workdir_path=WORKDIR, configfile="config/fail.yaml")
        )

        assert "--configfile config/fail.yaml" in transport.files[_marker()].decode()

    async def test_missing_app_dir_configfile_raises_launch_error(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        backend = ShellBackend(transport, _config())

        with pytest.raises(LaunchError, match="configfile not found"):
            await backend.create(
                JOB_ID,
                JobCreate(workdir_path=WORKDIR, configfile=".pypsa-app/gone.yaml"),
            )

        assert transport.files == {}

    async def test_empty_app_dir_configfile_is_still_staged(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        source = ".pypsa-app/sessions/s1/runs/1/config.yaml"
        transport.files[f"{WORKDIR}/{source}"] = b""
        backend = ShellBackend(transport, _config())

        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR, configfile=source))

        staged = control.control_file(WORKDIR, JOB_ID, control.CONFIG_FILE)
        assert transport.files[str(staged)] == b""

    async def test_oversized_app_dir_configfile_raises_launch_error(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        source = ".pypsa-app/sessions/s1/runs/1/config.yaml"
        transport.files[f"{WORKDIR}/{source}"] = b"x" * ((1 << 20) + 1)
        backend = ShellBackend(transport, _config())

        with pytest.raises(LaunchError, match="too large"):
            await backend.create(
                JOB_ID, JobCreate(workdir_path=WORKDIR, configfile=source)
            )

    async def test_git_probe_failure_raises_launch_error(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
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
        assert status.state == "queued"
        assert transport.spawn_attempts == 2

    @pytest.mark.parametrize(
        ("transport", "spec"),
        [
            (_FailsOnceWriteTransport(marker=True), JobCreate(workdir_path=WORKDIR)),
            (
                _FailsOnceWriteTransport(private=True),
                JobCreate(workdir_path=WORKDIR, store_token="tok"),
            ),
        ],
        ids=["marker", "store-token"],
    )
    async def test_a_failed_write_leaves_no_control_dir_and_a_retry_relaunches(
        self, transport: _FailsOnceWriteTransport, spec: JobCreate
    ) -> None:
        backend = ShellBackend(_git_ok(transport), _config())

        with pytest.raises(LaunchError, match="write boom"):
            await backend.create(JOB_ID, spec)

        assert _control_files(transport) == []

        status, created = await backend.create(JOB_ID, spec)

        assert created is True
        assert status.state == "queued"

    async def test_an_env_failure_leaves_no_control_dir_and_a_retry_relaunches(
        self,
    ) -> None:
        transport = _git_ok(FakeTransport(live_on_spawn=True))
        spec = JobCreate(workdir_path=WORKDIR)

        with pytest.raises(LaunchError, match="env boom"):
            await ShellBackend(transport, _config(), _FailingEnvs()).create(
                JOB_ID, spec
            )

        assert _control_files(transport) == []

        status, created = await ShellBackend(transport, _config(), _FixedEnvs()).create(
            JOB_ID, spec
        )

        assert created is True
        assert status.state == "queued"

    async def test_a_failed_cleanup_keeps_the_original_error(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        transport = _git_ok(_CleanupFailsTransport())
        backend = ShellBackend(transport, _config())

        with (
            caplog.at_level(logging.WARNING, logger="runner.backend"),
            pytest.raises(LaunchError, match="write boom"),
        ):
            await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert any(
            JOB_ID in record.getMessage() and record.levelno == logging.WARNING
            for record in caplog.records
        )

    async def test_a_cancelled_launch_leaves_no_control_dir(self) -> None:
        transport = _git_ok(_HangsOnMarkerTransport())
        backend = ShellBackend(transport, _config())

        task = asyncio.create_task(
            backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))
        )
        await transport.reached.wait()
        assert _control_files(transport) != []
        task.cancel()

        with pytest.raises(asyncio.CancelledError):
            await task

        assert _control_files(transport) == []


@pytest.mark.parametrize("dirty", [True, False])
def test_git_json_round_trips(*, dirty: bool) -> None:
    assert _parse_git(_dump_git("deadbeef", dirty=dirty)) == ("deadbeef", dirty, False)


class TestCreateQueued:
    async def test_does_not_look_at_the_pid_path_after_the_spawn(self) -> None:
        sized: list[str] = []

        class _Recording(FakeTransport):
            async def file_size(self, path: str) -> int | None:
                sized.append(path)
                return await super().file_size(path)

        transport = _Recording()
        backend = ShellBackend(transport, _config())

        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert _pid_path() not in sized

    async def test_returns_queued_without_waiting_for_a_pid(self) -> None:
        transport = FakeTransport()
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, " M x\n", "")
        backend = ShellBackend(transport, _config())

        status, created = await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert created is True
        assert (status.state, status.git_sha, status.git_dirty) == (
            "queued",
            "deadbeef",
            True,
        )
        assert transport.released == []

    async def test_stage_runs_after_the_sibling_check_before_any_write(self) -> None:
        events: list[str] = []

        class _Order(FakeTransport):
            async def list_dir(self, path: str) -> list[str]:
                events.append("list_dir")
                return await super().list_dir(path)

            async def stage(self, job_id: str, workdir: str, spec: JobCreate) -> None:
                events.append("stage")
                await super().stage(job_id, workdir, spec)

            async def write_file(
                self,
                path: str,
                content: str,
                *,
                executable: bool = False,
                private: bool = False,
            ) -> None:
                events.append("write_file")
                await super().write_file(
                    path, content, executable=executable, private=private
                )

        transport = _Order()
        backend = ShellBackend(transport, _config())
        spec = JobCreate(workdir_path=WORKDIR)

        await backend.create(JOB_ID, spec)

        assert events.index("list_dir") < events.index("stage")
        assert events.index("stage") < events.index("write_file")
        assert transport.staged == [(JOB_ID, WORKDIR, spec)]

    async def test_stage_is_skipped_for_an_existing_marker(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.alive_jobs.add(JOB_ID)
        backend = ShellBackend(transport, _config())

        _, created = await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert created is False
        assert transport.staged == []


class TestCreateWorkdirBusyGuard:
    async def test_raises_when_a_sibling_job_is_running(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        transport.files[_marker(SIBLING_ID)] = b"#!/bin/bash\n"
        transport.touch(_heartbeat_path(SIBLING_ID))
        backend = ShellBackend(transport, _config())

        with pytest.raises(WorkdirBusyError):
            await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        # Refused before ever touching git or writing this job's own files.
        assert transport.run_cwds == []
        assert _marker() not in transport.files
        assert transport.spawned == []

    async def test_raises_when_a_sibling_job_is_queued(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
        transport.files[_marker(SIBLING_ID)] = b"#!/bin/bash\n"
        transport.alive_jobs.add(SIBLING_ID)
        backend = ShellBackend(transport, _config())

        with pytest.raises(WorkdirBusyError):
            await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert transport.run_cwds == []
        assert _marker() not in transport.files
        assert transport.spawned == []

    async def test_exited_sibling_is_released_and_create_proceeds(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
        transport.files[_marker(SIBLING_ID)] = b"#!/bin/bash\n"
        transport.files[_exit_path(SIBLING_ID)] = b"0"
        backend = ShellBackend(transport, _config())

        _, created = await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert created is True
        assert SIBLING_ID in transport.released
        assert _marker() in transport.files

    async def test_exited_sibling_scan_reads_no_reason_or_git(self) -> None:
        transport = _Recording(live_on_spawn=True)
        transport.files[_marker(SIBLING_ID)] = b"#!/bin/bash\n"
        transport.files[_exit_path(SIBLING_ID)] = b"0"
        backend = ShellBackend(transport, _config())

        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        paths = [target for _, target in transport.calls]
        assert _reason_path(SIBLING_ID) not in paths
        assert _git_path(SIBLING_ID) not in paths
        assert paths.count(_marker(SIBLING_ID)) == 1

    async def test_proceeds_when_the_sibling_has_already_exited(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        transport.files[_marker(SIBLING_ID)] = b"#!/bin/bash\n"
        transport.files[_exit_path(SIBLING_ID)] = b"0"
        backend = ShellBackend(transport, _config())

        status, created = await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert created is True
        assert status.job_id == JOB_ID

    async def test_proceeds_when_the_sibling_exit_file_is_garbage(self) -> None:
        transport = FakeTransport(live_on_spawn=True)
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        transport.files[_marker(SIBLING_ID)] = b"#!/bin/bash\n"
        transport.files[_exit_path(SIBLING_ID)] = b"garbage"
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

    async def test_fresh_heartbeat_is_running(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.touch(_heartbeat_path())
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert status.state == "running"
        assert status.exit_code is None
        assert transport.released == []

    async def test_stale_heartbeat_is_exited_without_code_or_reason(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.touch(_heartbeat_path())
        transport.now += HEARTBEAT_STALE + 1
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert status.state == "exited"
        assert status.exit_code is None
        assert status.reason is None
        assert transport.released == [JOB_ID]

    async def test_no_heartbeat_and_not_alive_is_never_started(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert status.state == "exited"
        assert status.exit_code is None
        assert status.reason == REASON_NEVER_STARTED
        assert transport.released == [JOB_ID]

    async def test_no_heartbeat_but_alive_is_queued(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.alive_jobs.add(JOB_ID)
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert status.state == "queued"
        assert transport.released == []

    async def test_stale_heartbeat_but_alive_is_queued(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.touch(_heartbeat_path())
        transport.now += HEARTBEAT_STALE + 1
        transport.alive_jobs.add(JOB_ID)
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert status.state == "queued"

    async def test_exit_code_wins_over_a_fresh_heartbeat(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.touch(_heartbeat_path())
        transport.files[_exit_path()] = b"2"
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert (status.state, status.exit_code) == ("exited", 2)

    async def test_cancelled_marker_is_exited_whatever_the_heartbeat(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.touch(_heartbeat_path())
        transport.touch(_cancelled_path())
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert status.state == "exited"
        assert status.exit_code is None
        assert transport.released == [JOB_ID]

    async def test_missing_job_raises_not_found(self) -> None:
        backend = ShellBackend(FakeTransport(), _config())

        with pytest.raises(JobNotFoundError):
            await backend.status(JOB_ID, WORKDIR)

    @pytest.mark.parametrize(
        ("exit_bytes", "code"),
        [(b"0", 0), (b"137", 137), (b"-15", -15), (b" 2\n", 2)],
    )
    async def test_reads_a_valid_exit_code(self, exit_bytes: bytes, code: int) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = exit_bytes
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert (status.state, status.exit_code) == ("exited", code)

    @pytest.mark.parametrize("exit_bytes", [b"", b"  \n"])
    async def test_blank_exit_file_falls_through_to_the_heartbeat(
        self, exit_bytes: bytes
    ) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = exit_bytes
        transport.touch(_heartbeat_path())
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert status.state == "running"
        assert transport.released == []

    async def test_no_git_file_leaves_git_fields_unknown(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"0"
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert (status.git_sha, status.git_dirty) == (None, None)

    async def test_reads_a_well_formed_git_file(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"0"
        transport.files[_git_path()] = b'{"sha": "abc123", "dirty": true}'
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert (status.git_sha, status.git_dirty) == ("abc123", True)

    @pytest.mark.parametrize("exit_bytes", [b"1\x00", b"garbage"])
    async def test_unreadable_exit_file_is_exited_without_code(
        self, exit_bytes: bytes, caplog: pytest.LogCaptureFixture
    ) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = exit_bytes
        backend = ShellBackend(transport, _config())

        with caplog.at_level("WARNING", logger="runner.backend"):
            status = await backend.status(JOB_ID, WORKDIR)

        assert status.state == "exited"
        assert status.exit_code is None
        assert status.reason == REASON_UNREADABLE_EXIT
        assert transport.released == [JOB_ID]
        assert JOB_ID in caplog.text
        assert control.EXIT_FILE in caplog.text
        assert exit_bytes.decode().strip() not in caplog.text

    async def test_unreadable_exit_file_keeps_the_reason_file(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"garbage"
        transport.files[_reason_path()] = b"oom\n"
        backend = ShellBackend(transport, _config())

        with caplog.at_level("WARNING", logger="runner.backend"):
            status = await backend.status(JOB_ID, WORKDIR)

        assert (status.state, status.exit_code, status.reason) == (
            "exited",
            None,
            "oom",
        )
        assert control.EXIT_FILE in caplog.text

    @pytest.mark.parametrize("git_bytes", [b'{"sha": "ab', b"[]"])
    async def test_corrupt_git_file_leaves_git_fields_unknown(
        self, git_bytes: bytes, caplog: pytest.LogCaptureFixture
    ) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"0"
        transport.files[_git_path()] = git_bytes
        backend = ShellBackend(transport, _config())

        with caplog.at_level("WARNING", logger="runner.backend"):
            status = await backend.status(JOB_ID, WORKDIR)

        assert (status.state, status.exit_code) == ("exited", 0)
        assert (status.git_sha, status.git_dirty) == (None, None)
        assert JOB_ID in caplog.text
        assert control.GIT_FILE in caplog.text
        assert git_bytes.decode() not in caplog.text

    @pytest.mark.parametrize(
        ("git_bytes", "expected"),
        [
            (b'{"sha": 5, "dirty": "yes"}', (None, None)),
            (b'{"sha": "abc", "dirty": 1}', ("abc", None)),
        ],
    )
    async def test_wrongly_typed_git_fields_are_unknown(
        self,
        git_bytes: bytes,
        expected: tuple[str | None, bool | None],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"0"
        transport.files[_git_path()] = git_bytes
        backend = ShellBackend(transport, _config())

        with caplog.at_level("WARNING", logger="runner.backend"):
            status = await backend.status(JOB_ID, WORKDIR)

        assert (status.state, status.exit_code) == ("exited", 0)
        assert (status.git_sha, status.git_dirty) == expected
        assert JOB_ID in caplog.text
        assert control.GIT_FILE in caplog.text
        assert git_bytes.decode() not in caplog.text


class TestStatusProbeOrder:
    """Each derivation probes only what its rule needs, in a fixed order."""

    @staticmethod
    def _head() -> list[tuple[str, str]]:
        return [("file_size", _marker()), ("read_range", _exit_path())]

    @staticmethod
    def _tail_exited() -> list[tuple[str, str]]:
        return [
            ("release", JOB_ID),
            ("read_range", _reason_path()),
            ("read_range", _git_path()),
        ]

    async def test_exit_file_skips_cancelled_heartbeat_and_liveness(self) -> None:
        transport = _Recording()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"0"

        await ShellBackend(transport, _config()).status(JOB_ID, WORKDIR)

        assert transport.calls == self._head() + self._tail_exited()

    async def test_cancelled_marker_skips_heartbeat_and_liveness(self) -> None:
        transport = _Recording()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.touch(_cancelled_path())

        await ShellBackend(transport, _config()).status(JOB_ID, WORKDIR)

        assert transport.calls == [
            *self._head(),
            ("file_size", _cancelled_path()),
            *self._tail_exited(),
        ]

    async def test_fresh_heartbeat_skips_liveness_release_and_reason(self) -> None:
        transport = _Recording()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.touch(_heartbeat_path())

        await ShellBackend(transport, _config()).status(JOB_ID, WORKDIR)

        assert transport.calls == [
            *self._head(),
            ("file_size", _cancelled_path()),
            ("age", _heartbeat_path()),
            ("read_range", _git_path()),
        ]

    async def test_stale_heartbeat_and_alive_probes_liveness_without_release(
        self,
    ) -> None:
        transport = _Recording()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.touch(_heartbeat_path())
        transport.now += HEARTBEAT_STALE + 1
        transport.alive_jobs.add(JOB_ID)

        await ShellBackend(transport, _config()).status(JOB_ID, WORKDIR)

        assert transport.calls == [
            *self._head(),
            ("file_size", _cancelled_path()),
            ("age", _heartbeat_path()),
            ("is_alive", JOB_ID),
            ("read_range", _git_path()),
        ]

    async def test_no_heartbeat_and_dead_probes_everything(self) -> None:
        transport = _Recording()
        transport.files[_marker()] = b"#!/bin/bash\n"

        await ShellBackend(transport, _config()).status(JOB_ID, WORKDIR)

        assert transport.calls == [
            *self._head(),
            ("file_size", _cancelled_path()),
            ("age", _heartbeat_path()),
            ("is_alive", JOB_ID),
            *self._tail_exited(),
        ]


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
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        FakeClock().install(monkeypatch, "runner.backend")
        transport = _SlowToDieTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"999"
        backend = ShellBackend(transport, _config())

        result = await backend.cancel(JOB_ID, WORKDIR)

        assert (JOB_ID, False) in transport.terminated
        assert (JOB_ID, True) in transport.terminated
        assert result.state == "exited"

    async def test_instant_transport_gets_ten_polls_before_the_forced_kill(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        clock = FakeClock()
        clock.install(monkeypatch, "runner.backend")
        transport = _CountingSlowToDieTransport(clock)
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"999"
        backend = ShellBackend(transport, _config())

        result = await backend.cancel(JOB_ID, WORKDIR)

        assert transport.probes_before_force == 10
        assert (JOB_ID, True) in transport.terminated
        assert result.state == "exited"

    async def test_slow_probe_reaches_the_forced_kill_within_the_budget(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Each probe costs an SSH round trip on slurm-ssh, so the budget is
        wall-clock time, not a count of polls."""
        clock = FakeClock()
        clock.install(monkeypatch, "runner.backend")
        transport = _CountingSlowToDieTransport(clock, probe_cost=2.0)
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"999"
        backend = ShellBackend(transport, _config())

        await backend.cancel(JOB_ID, WORKDIR)

        assert (JOB_ID, True) in transport.terminated
        assert transport.probes_before_force == 2
        assert transport.soft_at is not None
        assert transport.forced_at is not None
        assert transport.forced_at - transport.soft_at <= 5.0 + 0.5

    async def test_writes_the_cancelled_marker_and_reads_exited(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.touch(_heartbeat_path())
        transport.alive_jobs.add(JOB_ID)
        backend = ShellBackend(transport, _config())

        result = await backend.cancel(JOB_ID, WORKDIR)

        assert _cancelled_path() in transport.files
        assert result.state == "exited"
        # A heartbeat the dying wrapper touched after the cancel changes nothing.
        transport.touch(_heartbeat_path())
        assert (await backend.status(JOB_ID, WORKDIR)).state == "exited"

    async def test_pid_appearing_mid_wait_is_signalled(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A wrapper spawned just before the cancel writes its pid late, so
        `terminate` is retried on each poll until it signals something."""
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.alive_jobs.add(JOB_ID)
        polls = 0

        async def _sleep(delay: float) -> None:
            nonlocal polls
            polls += 1
            if polls == 2:
                transport.files[_pid_path()] = b"999"

        async def terminate(job_id: str, workdir: str, *, force: bool = False) -> bool:
            transport.terminated.append((job_id, force))
            if _pid_path() not in transport.files:
                return False
            transport.alive_jobs.discard(job_id)
            return True

        monkeypatch.setattr("runner.backend.asyncio.sleep", _sleep)
        transport.terminate = terminate  # type: ignore[method-assign]
        backend = ShellBackend(transport, _config())

        result = await backend.cancel(JOB_ID, WORKDIR)

        assert result.state == "exited"
        assert transport.terminated.count((JOB_ID, False)) >= 2
        assert (JOB_ID, True) not in transport.terminated
        assert not transport.alive_jobs

    async def test_is_a_no_op_once_already_exited(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"0"
        backend = ShellBackend(transport, _config())

        result = await backend.cancel(JOB_ID, WORKDIR)

        assert result.state == "exited"
        assert transport.terminated == []

    async def test_removes_the_storage_prefix_after_a_forced_kill(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        FakeClock().install(monkeypatch, "runner.backend")
        transport = _SlowToDieTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"999"
        site_tier = "/cache"
        prefix = storage_prefix_path(site_tier, JOB_ID)
        transport.files[f"{prefix}/incomplete.marker"] = b"x"
        backend = ShellBackend(transport, _config(site_tier=site_tier))

        await backend.cancel(JOB_ID, WORKDIR)

        assert not any(key.startswith(prefix) for key in transport.files)

    async def test_no_storage_prefix_removal_without_site_tier(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        FakeClock().install(monkeypatch, "runner.backend")
        transport = _SlowToDieTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"999"
        backend = ShellBackend(transport, _config())

        # Must not raise even though there is no site_tier to compute a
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
        site_tier = "/cache"
        prefix = storage_prefix_path(site_tier, JOB_ID)
        transport.files[f"{prefix}/leftover"] = b"x"
        backend = ShellBackend(transport, _config(site_tier=site_tier))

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

    async def test_probe_detail_degrades_health_and_is_reported(self) -> None:
        transport = FakeTransport()
        transport.probe_detail = "KVM is not available on this host"
        backend = ShellBackend(transport, RunnerConfig(local_runtime="unsafe-process"))

        result = await backend.health()

        assert result.status == "degraded"
        assert result.transport is False
        assert result.detail == "KVM is not available on this host"

    async def test_healthy_probe_leaves_detail_unset(self) -> None:
        backend = ShellBackend(
            FakeTransport(), RunnerConfig(local_runtime="unsafe-process")
        )

        result = await backend.health()

        assert result.detail is None

    async def test_reports_disabled_runtime(self) -> None:
        transport = FakeTransport()
        backend = ShellBackend(transport, RunnerConfig(local_runtime="disabled"))

        result = await backend.health()

        assert result.runtime == "disabled"

    async def test_reports_all_six_fields_from_vm_health(self) -> None:
        transport = FakeTransport()
        transport.health_report = VmHealth(
            kvm_available=True,
            image_digest="sha256:x",
            vm_cpus=4,
            vm_memory_mib=8192,
            max_vms=2,
            host_memory_mib=65536,
            view_roots=[],
        )
        backend = ShellBackend(transport, RunnerConfig(local_runtime="microvm"))

        result = await backend.health()

        assert result.image_digest == "sha256:x"
        assert result.kvm_available is True
        assert result.vm_cpus == 4
        assert result.vm_memory_mib == 8192
        assert result.max_vms == 2
        assert result.host_memory_mib == 65536
        assert backend.image_digest == "sha256:x"

    async def test_no_vm_health_leaves_all_six_fields_none(self) -> None:
        backend = ShellBackend(
            FakeTransport(), RunnerConfig(local_runtime="unsafe-process")
        )

        result = await backend.health()

        assert result.image_digest is None
        assert result.kvm_available is None
        assert result.vm_cpus is None
        assert result.vm_memory_mib is None
        assert result.max_vms is None
        assert result.host_memory_mib is None
        assert backend.image_digest is None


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


class _MirrorTransport(FakeTransport):
    """A transport whose target sees `/work` as `/mirror`."""

    async def target_path(self, path: str) -> str:
        return path.replace("/work", "/mirror", 1)


class TestTargetPath:
    async def test_the_default_leaves_the_wrapper_paths_alone(self) -> None:
        transport = FakeTransport()
        backend = ShellBackend(
            transport, _config(pixi_path="/opt/pixi", site_tier="/work/cache")
        )

        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        script = transport.files[_marker()].decode()
        assert f"CTL={control.control_dir(WORKDIR, JOB_ID)}\n" in script
        assert "/opt/pixi" in script
        assert "/mirror" not in script

    async def test_a_mirroring_transport_rewrites_ctl_pixi_and_cache(self) -> None:
        transport = _MirrorTransport()
        backend = ShellBackend(
            transport, _config(pixi_path="/work/pixi", site_tier="/work/cache")
        )

        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        script = transport.files[_marker()].decode()
        mirrored_ctl = str(control.control_dir(WORKDIR, JOB_ID)).replace(
            "/work", "/mirror", 1
        )
        assert f"CTL={mirrored_ctl}\n" in script
        assert "/mirror/pixi " in script
        assert "/mirror/cache" in script
        assert "/work/" not in script

    async def test_file_verbs_still_get_hub_paths(self) -> None:
        transport = _MirrorTransport()
        backend = ShellBackend(transport, _config())

        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert _marker() in transport.files
        assert not any(key.startswith("/mirror") for key in transport.files)


class TestBuildBackendRefusals:
    def test_refuses_slurm(self) -> None:
        with pytest.raises(LaunchError, match="caller-built transport"):
            build_backend(RunnerConfig(local_runtime="slurm"))

    def test_refuses_microvm(self) -> None:
        with pytest.raises(LaunchError, match="caller-built transport"):
            build_backend(
                RunnerConfig(
                    local_runtime="microvm",
                    pixi=PixiLayout.from_root("/p"),
                )
            )


class TestReadTextIsOneCall:
    async def test_a_sibling_scan_reads_without_a_size_probe(self) -> None:
        sized: list[str] = []

        class _Recording(FakeTransport):
            async def file_size(self, path: str) -> int | None:
                sized.append(path)
                return await super().file_size(path)

        transport = _Recording()
        transport.files[_exit_path()] = b"0\n"
        backend = ShellBackend(transport, _config())

        assert await backend._read_text(_exit_path()) == "0\n"
        assert await backend._read_text(_exit_path("nope")) is None
        assert sized == []
