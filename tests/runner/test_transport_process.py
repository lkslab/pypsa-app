"""`ProcessTransport` cases a fake cannot mirror: real processes, modes and pid files.

The file operations it shares with `FakeTransport` run over both in
`tests/support/fakes/test_transport.py`.
"""

from __future__ import annotations

import asyncio
import os
import stat
import time
from pathlib import Path

import pytest

from runner import control
from runner.errors import TransportError
from runner.transports.local_files import LocalFiles
from runner.transports.process import ProcessTransport
from tests.support.waiting import async_wait_for

JOB_ID = "job-1"


@pytest.fixture
def transport() -> ProcessTransport:
    return ProcessTransport(10.0)


class TestRun:
    async def test_captures_stdout_and_nonzero_exit(self, transport):
        result = await transport.run("echo hello; exit 3")
        assert result.stdout == "hello\n"
        assert result.exit_status == 3

    async def test_captures_stderr(self, transport):
        result = await transport.run("echo oops 1>&2")
        assert result.stderr == "oops\n"

    async def test_timeout_raises_transport_error(self, transport):
        with pytest.raises(TransportError):
            await transport.run("sleep 5", timeout=0.1)


class TestUsage:
    async def test_reports_nothing(self, transport):
        assert await transport.usage(JOB_ID, "/work") == []


class TestWriteFile:
    async def test_creates_parents_and_sets_executable_bit(self, transport, tmp_path):
        path = tmp_path / "nested" / "dir" / "script.sh"
        await transport.write_file(str(path), "#!/bin/bash\necho hi\n", executable=True)
        assert path.read_text() == "#!/bin/bash\necho hi\n"
        assert path.stat().st_mode & stat.S_IXUSR

    async def test_not_executable_by_default(self, transport, tmp_path):
        path = tmp_path / "plain.txt"
        await transport.write_file(str(path), "content")
        assert not path.stat().st_mode & stat.S_IXUSR


class TestSpawnDetachedIsAliveAndTerminate:
    async def test_spawn_returns_immediately_and_pid_file_appears(
        self, transport, tmp_path
    ):
        workdir = tmp_path / "work"
        workdir.mkdir()
        pid_path = Path(control.control_dir(str(workdir), JOB_ID)) / control.PID_FILE
        pid_path.parent.mkdir(parents=True)
        script = tmp_path / "run.sh"
        script.write_text(f'#!/bin/bash\necho $$ > "{pid_path}"\nsleep 30\n')
        script.chmod(0o755)

        start = time.monotonic()
        await transport.spawn_detached(str(script), job_id=JOB_ID, workdir=str(workdir))
        elapsed = time.monotonic() - start
        assert elapsed < 2

        await async_wait_for(
            lambda: (pid_path.exists() and pid_path.read_text().strip()) or None,
            timeout=15.0,
            message="pid file never appeared",
        )

        assert await transport.is_alive(JOB_ID, str(workdir)) is True
        assert await transport.terminate(JOB_ID, str(workdir), force=True) is True

        async def gone() -> bool | None:
            return (not await transport.is_alive(JOB_ID, str(workdir))) or None

        await async_wait_for(gone, timeout=15.0, message="process never died")
        assert await transport.is_alive(JOB_ID, str(workdir)) is False

    async def test_terminate_is_false_when_pid_file_is_missing(
        self, transport, tmp_path
    ):
        workdir = tmp_path / "work"
        workdir.mkdir()

        assert await transport.terminate(JOB_ID, str(workdir)) is False
        assert await transport.is_alive(JOB_ID, str(workdir)) is False


class TestIsAliveWithoutPidFile:
    @staticmethod
    def _run_script(tmp_path: Path) -> Path:
        workdir = tmp_path / "work"
        script = control.control_file(str(workdir), JOB_ID, control.RUN_SCRIPT)
        Path(script).parent.mkdir(parents=True)
        Path(script).write_text("#!/bin/bash\n")
        return Path(script)

    async def test_fresh_run_script_reads_as_alive(self, transport, tmp_path):
        self._run_script(tmp_path)

        assert await transport.is_alive(JOB_ID, str(tmp_path / "work")) is True

    async def test_run_script_older_than_launch_timeout_reads_as_dead(self, tmp_path):
        transport = ProcessTransport(launch_timeout=10.0)
        script = self._run_script(tmp_path)
        past = time.time() - 60
        os.utime(script, (past, past))

        assert await transport.is_alive(JOB_ID, str(tmp_path / "work")) is False

    async def test_missing_run_script_reads_as_dead(self, transport, tmp_path):
        assert await transport.is_alive(JOB_ID, str(tmp_path / "work")) is False

    async def test_dead_pid_reads_as_dead(self, transport, tmp_path):
        script = self._run_script(tmp_path)
        pid_path = script.parent / control.PID_FILE
        proc = await asyncio.create_subprocess_exec("true")
        await proc.wait()
        pid_path.write_text(str(proc.pid))

        assert await transport.is_alive(JOB_ID, str(tmp_path / "work")) is False


class TestProbe:
    async def test_local_execution_is_healthy(self, transport):
        assert await transport.probe() is None


def test_is_a_local_files_subclass_defining_none_of_its_names() -> None:
    assert issubclass(ProcessTransport, LocalFiles)
    shared = set(vars(ProcessTransport)) & set(vars(LocalFiles))
    assert {n for n in shared if not n.startswith(("__", "_abc"))} == set()
