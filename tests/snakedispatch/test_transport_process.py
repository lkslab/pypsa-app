from __future__ import annotations

import asyncio
import stat
import time
from pathlib import Path

import pytest

from snakedispatch import control
from snakedispatch.transport import TransportError
from snakedispatch.transports.process import ProcessTransport

JOB_ID = "job-1"


@pytest.fixture
def transport() -> ProcessTransport:
    return ProcessTransport()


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
