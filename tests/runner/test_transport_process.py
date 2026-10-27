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


class TestReadRange:
    async def test_missing_file_is_empty(self, transport, tmp_path):
        data = await transport.read_range(str(tmp_path / "missing"), 0, 10)
        assert data == b""

    async def test_offset_past_eof_is_empty(self, transport, tmp_path):
        path = tmp_path / "file.txt"
        path.write_bytes(b"hello")
        data = await transport.read_range(str(path), 100, 10)
        assert data == b""

    async def test_reads_requested_range(self, transport, tmp_path):
        path = tmp_path / "file.txt"
        path.write_bytes(b"0123456789")
        data = await transport.read_range(str(path), 2, 3)
        assert data == b"234"


class TestFileSize:
    async def test_none_for_missing(self, transport, tmp_path):
        assert await transport.file_size(str(tmp_path / "missing")) is None

    async def test_returns_size(self, transport, tmp_path):
        path = tmp_path / "file.txt"
        path.write_bytes(b"12345")
        assert await transport.file_size(str(path)) == 5


class TestListDir:
    async def test_missing_directory_is_empty(self, transport, tmp_path):
        assert await transport.list_dir(str(tmp_path / "missing")) == []

    async def test_lists_child_names(self, transport, tmp_path):
        (tmp_path / "a").mkdir()
        (tmp_path / "b").write_text("x")

        names = await transport.list_dir(str(tmp_path))

        assert set(names) == {"a", "b"}


class TestSpawnDetachedIsAliveAndTerminate:
    @staticmethod
    async def _wait_for_pid_file(pid_path) -> None:
        for _ in range(50):
            if pid_path.exists() and pid_path.read_text().strip():
                return
            await asyncio.sleep(0.1)
        pytest.fail("pid file never appeared")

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

        await self._wait_for_pid_file(pid_path)

        assert await transport.is_alive(JOB_ID, str(workdir)) is True
        assert await transport.terminate(JOB_ID, str(workdir), force=True) is True
        for _ in range(50):
            if not await transport.is_alive(JOB_ID, str(workdir)):
                break
            await asyncio.sleep(0.1)
        assert await transport.is_alive(JOB_ID, str(workdir)) is False

    async def test_terminate_is_false_when_pid_file_is_missing(
        self, transport, tmp_path
    ):
        workdir = tmp_path / "work"
        workdir.mkdir()

        assert await transport.terminate(JOB_ID, str(workdir)) is False
        assert await transport.is_alive(JOB_ID, str(workdir)) is False


class TestAge:
    async def test_missing_path_is_none(self, transport, tmp_path):
        assert await transport.age(str(tmp_path / "missing")) is None

    async def test_fresh_file_is_under_a_second(self, transport, tmp_path):
        path = tmp_path / "heartbeat"
        path.write_text("")

        age = await transport.age(str(path))

        assert age is not None
        assert 0 <= age < 1

    async def test_backdated_file_reports_its_age(self, transport, tmp_path):
        path = tmp_path / "heartbeat"
        path.write_text("")
        past = time.time() - 120
        os.utime(path, (past, past))

        age = await transport.age(str(path))

        assert age is not None
        assert 119 < age < 125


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
