"""`ShellBackend` over `FakeTransport`, exercises the SSH-shaped paths.

Every scenario that needs to control exactly what a fake process does under
signals (stays alive through a liveness poll, dies at once) gets its own
tiny `FakeTransport` subclass local to this file, rather than teaching the
shared `FakeTransport` more tricks than the rest of the suite needs.
"""

from __future__ import annotations

import signal

import pytest

from snakedispatch import control
from snakedispatch.backend import (
    JobNotFoundError,
    LaunchError,
    LocalRunsDisabledError,
    ShellBackend,
)
from snakedispatch.config import LauncherConfig
from snakedispatch.models import JobCreate
from snakedispatch.plugin import DEPLOYED_PLUGIN_PATH
from snakedispatch.transport import CommandResult
from tests.snakedispatch.fakes import FakeTransport

WORKDIR = "/work/project"
JOB_ID = "job-1"


def _config(**overrides: object) -> LauncherConfig:
    # Most of this file's scenarios exercise `create`/`cancel`/`delete`, which
    # need runs enabled; `TestLocalRunsDisabled` overrides `local_runtime`
    # back to the real default to exercise the refusal itself.
    overrides.setdefault("local_runtime", "unsafe-process")
    return LauncherConfig(**overrides)  # type: ignore[arg-type]


def _marker() -> str:
    return str(control.control_file(WORKDIR, JOB_ID, control.RUN_SCRIPT))


def _pid_path() -> str:
    return str(control.control_file(WORKDIR, JOB_ID, control.PID_FILE))


def _exit_path() -> str:
    return str(control.control_file(WORKDIR, JOB_ID, control.EXIT_FILE))


def _console_path() -> str:
    return str(control.control_file(WORKDIR, JOB_ID, control.CONSOLE_LOG))


class _RecordingTransport(FakeTransport):
    """Records each `run` call's `cwd`, and simulates the wrapper writing its
    own pid the instant it is spawned, so `create` never has to poll.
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

    async def spawn_detached(self, script: str, *, cwd: str) -> None:
        await super().spawn_detached(script, cwd=cwd)
        pid_path = script.rsplit("/", 1)[0] + f"/{control.PID_FILE}"
        self.files[pid_path] = b"4242"


class _SlowToDieTransport(FakeTransport):
    """Never dies from SIGTERM during a liveness poll, SIGKILL kills it at once."""

    def __init__(self) -> None:
        super().__init__()
        self._dead = False

    async def kill_group(self, pid: int, sig: int) -> bool:
        self.killed.append((pid, sig))
        if sig == signal.SIGKILL:
            self._dead = True
            return False
        return not self._dead


class _ExitsDuringLivenessProbeTransport(FakeTransport):
    """Simulates the wrapper writing the exit file and dying in the window
    between `status`'s first exit-file read and its liveness probe.
    """

    async def kill_group(self, pid: int, sig: int) -> bool:
        self.files[_exit_path()] = b"0"
        return await super().kill_group(pid, sig)


class _DiesOnAnySignalTransport(FakeTransport):
    """Reports dead as soon as any non-zero signal has been sent."""

    def __init__(self) -> None:
        super().__init__()
        self._dead = False

    async def kill_group(self, pid: int, sig: int) -> bool:
        self.killed.append((pid, sig))
        if sig != 0:
            self._dead = True
            return True
        return not self._dead


class TestCreate:
    async def test_issues_git_commands_with_workdir_as_cwd(self) -> None:
        transport = _RecordingTransport()
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        backend = ShellBackend(transport, _config())

        await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert transport.run_cwds == [WORKDIR, WORKDIR, WORKDIR]

    async def test_writes_the_five_files(self) -> None:
        transport = _RecordingTransport()
        transport.responses["rev-parse HEAD"] = CommandResult(0, "deadbeef\n", "")
        transport.responses["status --porcelain"] = CommandResult(0, "", "")
        backend = ShellBackend(transport, _config())
        spec = JobCreate(
            workdir_path=WORKDIR,
            extra_files={"license.txt": "MIT", "config/local.yaml": "a: 1\n"},
        )

        await backend.create(JOB_ID, spec)

        cdir = str(control.control_dir(WORKDIR, JOB_ID))
        expected = {
            f"{cdir}/{control.GIT_FILE}",
            f"{cdir}/{control.PLUGIN_DIR}/{DEPLOYED_PLUGIN_PATH}",
            f"{cdir}/{control.RUN_SCRIPT}",
            f"{WORKDIR}/license.txt",
            f"{WORKDIR}/config/local.yaml",
        }
        # `_RecordingTransport.spawn_detached` also drops a pid file, standing
        # in for the wrapper process actually starting. `create` itself only
        # ever writes the five files above.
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


class TestStatus:
    async def test_maps_exitcode(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"3"
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert status.state == "exited"
        assert status.exit_code == 3

    async def test_maps_live_pid_to_running(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"555"
        transport.alive_pids.add(555)
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert status.state == "running"
        assert status.exit_code is None

    async def test_maps_dead_pid_to_exited_without_exit_code(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"556"
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert status.state == "exited"
        assert status.exit_code is None

    async def test_no_pid_or_exitcode_is_queued(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        backend = ShellBackend(transport, _config())

        status = await backend.status(JOB_ID, WORKDIR)

        assert status.state == "queued"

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
        # Not in alive_pids: the liveness probe reports the group gone,
        # racing with the exit file that appears in that same call.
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
    async def test_sends_term_then_kill_after_the_liveness_poll(self) -> None:
        transport = _SlowToDieTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"999"
        backend = ShellBackend(transport, _config())

        result = await backend.cancel(JOB_ID, WORKDIR)

        assert (999, signal.SIGTERM) in transport.killed
        assert (999, signal.SIGKILL) in transport.killed
        assert any(cmd.startswith("scancel:") for cmd in transport.commands)
        assert result.state == "exited"

    async def test_is_a_no_op_once_already_exited(self) -> None:
        transport = FakeTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_exit_path()] = b"0"
        backend = ShellBackend(transport, _config())

        result = await backend.cancel(JOB_ID, WORKDIR)

        assert result.state == "exited"
        assert transport.killed == []


class TestDelete:
    async def test_cancels_a_running_job_first(self) -> None:
        transport = _DiesOnAnySignalTransport()
        transport.files[_marker()] = b"#!/bin/bash\n"
        transport.files[_pid_path()] = b"123"
        backend = ShellBackend(transport, _config())

        await backend.delete(JOB_ID, WORKDIR)

        assert (123, signal.SIGTERM) in transport.killed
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


class TestLocalRunsDisabled:
    async def test_create_raises_when_process_transport_is_disabled(self) -> None:
        transport = FakeTransport()
        backend = ShellBackend(
            transport, LauncherConfig(transport="process", local_runtime="disabled")
        )

        with pytest.raises(LocalRunsDisabledError):
            await backend.create(JOB_ID, JobCreate(workdir_path=WORKDIR))

        assert transport.files == {}


class TestHealth:
    async def test_reports_transport_and_runtime(self) -> None:
        transport = FakeTransport()
        backend = ShellBackend(
            transport,
            LauncherConfig(transport="process", local_runtime="unsafe-process"),
        )

        result = await backend.health()

        assert result.status == "ok"
        assert result.transport is True
        assert result.runtime == "unsafe-process"
        assert result.image_digest is None
        assert result.kvm_available is None

    async def test_reports_disabled_runtime(self) -> None:
        transport = FakeTransport()
        backend = ShellBackend(
            transport, LauncherConfig(transport="process", local_runtime="disabled")
        )

        result = await backend.health()

        assert result.runtime == "disabled"
