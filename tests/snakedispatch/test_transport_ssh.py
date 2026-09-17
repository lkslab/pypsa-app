from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import asyncssh
import pytest

from snakedispatch.transport import SSHConfig, TransportError
from snakedispatch.transports.ssh import SSHTransport

JOB_ID = "job-1"
WORKDIR = "/scratch/jobs/1"


@pytest.fixture
def config() -> SSHConfig:
    return SSHConfig(host="hpc.example.com", user="testuser")


@pytest.fixture
def transport(config) -> SSHTransport:
    return SSHTransport(config)


def _ok_result(stdout: str = "", exit_status: int = 0):
    result = MagicMock()
    result.exit_status = exit_status
    result.stdout = stdout
    result.stderr = ""
    return result


class _RemoteProcess:
    """Minimal async-context stand-in for an asyncssh remote process."""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False

    async def wait(self) -> int:
        return 0


class TestRunRetry:
    async def test_reconnects_once_on_stale_connection_then_succeeds(self, transport):
        mock_conn = AsyncMock()
        mock_conn.run = AsyncMock(return_value=_ok_result("output"))

        get_conn_calls = 0

        async def get_conn():
            nonlocal get_conn_calls
            get_conn_calls += 1
            if get_conn_calls == 1:
                raise OSError("stale connection")
            return mock_conn

        with (
            patch.object(transport, "_get_conn", side_effect=get_conn),
            patch.object(transport, "_close_conn", new=AsyncMock()) as mock_close,
        ):
            result = await transport.run("echo hello")

        mock_close.assert_called_once()
        assert get_conn_calls == 2
        assert result.exit_status == 0
        assert result.stdout == "output"

    async def test_raises_transport_error_after_second_failure(self, transport):
        with (
            patch.object(transport, "_get_conn", side_effect=OSError("gone")),
            patch.object(transport, "_close_conn", new=AsyncMock()),
            pytest.raises(TransportError),
        ):
            await transport.run("echo hello")

    async def test_cwd_is_prefixed_with_cd(self, transport):
        mock_conn = AsyncMock()
        mock_conn.run = AsyncMock(return_value=_ok_result())

        with patch.object(
            transport, "_get_conn", new=AsyncMock(return_value=mock_conn)
        ):
            await transport.run("snakemake", cwd="/scratch/jobs/1")

        run_cmd = mock_conn.run.call_args.args[0]
        assert run_cmd.startswith("cd /scratch/jobs/1 && ")
        assert run_cmd.endswith("snakemake")


class TestSpawnDetached:
    async def test_command_has_nohup_ampersand_and_cwd(self, transport):
        conn = MagicMock()
        conn.create_process = MagicMock(return_value=_RemoteProcess())

        with patch.object(transport, "_get_conn", new=AsyncMock(return_value=conn)):
            await transport.spawn_detached(
                ".pypsa-app/.run.sh", job_id=JOB_ID, workdir="/scratch/jobs/1"
            )

        cmd = conn.create_process.call_args.args[0]
        assert "nohup bash .pypsa-app/.run.sh" in cmd
        assert cmd.rstrip().endswith("&")
        assert "/scratch/jobs/1" in cmd

    async def test_script_path_is_shell_quoted(self, transport):
        conn = MagicMock()
        conn.create_process = MagicMock(return_value=_RemoteProcess())

        with patch.object(transport, "_get_conn", new=AsyncMock(return_value=conn)):
            await transport.spawn_detached(
                "a dir/.run.sh; rm -rf /", job_id=JOB_ID, workdir="/scratch/jobs/1"
            )

        cmd = conn.create_process.call_args.args[0]
        assert "nohup bash 'a dir/.run.sh; rm -rf /'" in cmd

    async def test_connection_drop_during_wait_does_not_respawn(self, transport):
        """Once create_process succeeds the process is launched. A failure in
        proc.wait() (or __aexit__) must not trigger _with_retry's reconnect,
        which would call create_process, and so launch the process, again.
        """

        class _FailingWaitProcess:
            async def wait(self) -> int:
                raise OSError("connection dropped")

        class _ProcessContextManager:
            def __init__(self) -> None:
                self.aexit_calls = 0

            async def __aenter__(self) -> _FailingWaitProcess:
                return _FailingWaitProcess()

            async def __aexit__(self, *exc_info: object) -> bool:
                self.aexit_calls += 1
                return False

        proc_cm = _ProcessContextManager()
        conn = MagicMock()
        create_calls: list[str] = []

        def _create_process(cmd: str, *args, **kwargs):
            create_calls.append(cmd)
            return proc_cm

        conn.create_process = MagicMock(side_effect=_create_process)

        with patch.object(transport, "_get_conn", new=AsyncMock(return_value=conn)):
            await transport.spawn_detached(
                ".pypsa-app/.run.sh", job_id=JOB_ID, workdir="/scratch/jobs/1"
            )

        assert len(create_calls) == 1
        assert proc_cm.aexit_calls == 1


class TestTerminate:
    async def test_renders_sigterm_by_default(self, transport):
        calls: list[str] = []

        async def run_ssh(cmd, **kwargs):
            calls.append(cmd)
            return _ok_result()

        with (
            patch.object(transport, "read_pid", new=AsyncMock(return_value=4242)),
            patch.object(transport, "_run_ssh", side_effect=run_ssh),
        ):
            ok = await transport.terminate(JOB_ID, WORKDIR)

        assert ok is True
        assert "kill -15 -- -$(ps -o pgid= -p 4242 | tr -d ' ')" in calls[0]

    async def test_renders_sigkill_when_forced(self, transport):
        calls: list[str] = []

        async def run_ssh(cmd, **kwargs):
            calls.append(cmd)
            return _ok_result()

        with (
            patch.object(transport, "read_pid", new=AsyncMock(return_value=4242)),
            patch.object(transport, "_run_ssh", side_effect=run_ssh),
        ):
            ok = await transport.terminate(JOB_ID, WORKDIR, force=True)

        assert ok is True
        assert "kill -9 -- -$(ps -o pgid= -p 4242 | tr -d ' ')" in calls[0]

    async def test_false_when_pid_file_is_missing(self, transport):
        with patch.object(transport, "read_pid", new=AsyncMock(return_value=None)):
            assert await transport.terminate(JOB_ID, WORKDIR) is False

    async def test_false_on_nonzero_exit(self, transport):
        async def run_ssh(cmd, **kwargs):
            return _ok_result(exit_status=1)

        with (
            patch.object(transport, "read_pid", new=AsyncMock(return_value=4242)),
            patch.object(transport, "_run_ssh", side_effect=run_ssh),
        ):
            assert await transport.terminate(JOB_ID, WORKDIR) is False


class TestIsAlive:
    async def test_true_when_pid_present_and_signal_zero_succeeds(self, transport):
        with (
            patch.object(transport, "read_pid", new=AsyncMock(return_value=4242)),
            patch.object(
                transport, "_run_ssh", new=AsyncMock(return_value=_ok_result())
            ),
        ):
            assert await transport.is_alive(JOB_ID, WORKDIR) is True

    async def test_false_when_pid_file_is_missing(self, transport):
        with patch.object(transport, "read_pid", new=AsyncMock(return_value=None)):
            assert await transport.is_alive(JOB_ID, WORKDIR) is False


class TestListDir:
    async def test_maps_no_such_file_to_empty_list(self, transport):
        class _Sftp:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc_info):
                return False

            async def listdir(self, path):
                raise asyncssh.SFTPNoSuchFile("missing")

        conn = MagicMock()
        conn.start_sftp_client = MagicMock(return_value=_Sftp())

        with patch.object(transport, "_get_conn", new=AsyncMock(return_value=conn)):
            result = await transport.list_dir("/scratch/jobs")

        assert result == []

    async def test_returns_child_names_without_dot_entries(self, transport):
        class _Sftp:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc_info):
                return False

            async def listdir(self, path):
                return [".", "..", "job-1", "job-2"]

        conn = MagicMock()
        conn.start_sftp_client = MagicMock(return_value=_Sftp())

        with patch.object(transport, "_get_conn", new=AsyncMock(return_value=conn)):
            result = await transport.list_dir("/scratch/jobs")

        assert set(result) == {"job-1", "job-2"}


class TestCancelSchedulerJobs:
    async def test_cancel_scheduler_jobs_builds_expected_command(self, transport):
        calls: list[str] = []

        async def run_ssh(cmd, **kwargs):
            calls.append(cmd)
            return _ok_result()

        with patch.object(transport, "_run_ssh", side_effect=run_ssh):
            await transport.cancel_scheduler_jobs("/scratch/jobs/1")

        cmd = calls[0]
        assert "squeue --user=testuser" in cmd
        assert "/scratch/jobs/1" in cmd
        assert "scancel" in cmd


class TestProbe:
    async def test_returns_false_on_os_error(self, transport):
        with patch.object(transport, "_run_ssh", side_effect=OSError("down")):
            assert await transport.probe() is False

    async def test_returns_true_on_success(self, transport):
        with patch.object(
            transport, "_run_ssh", new=AsyncMock(return_value=_ok_result())
        ):
            assert await transport.probe() is True

    async def test_returns_false_on_nonzero_exit(self, transport):
        with patch.object(
            transport,
            "_run_ssh",
            new=AsyncMock(return_value=_ok_result(exit_status=1)),
        ):
            assert await transport.probe() is False


class TestConnectionFailureSurfacesAsTransportError:
    """A stale connection must raise `TransportError`, never a raw asyncssh/OS error.

    `write_file`, `read_range`, `file_size` and `spawn_detached` all go
    through `_with_retry` for exactly this reason.
    """

    async def test_write_file_raises_transport_error(self, transport):
        with (
            patch.object(transport, "_get_conn", side_effect=OSError("gone")),
            patch.object(transport, "_close_conn", new=AsyncMock()),
            pytest.raises(TransportError),
        ):
            await transport.write_file("/scratch/jobs/1/out.txt", "content")

    async def test_read_range_raises_transport_error(self, transport):
        with (
            patch.object(transport, "_get_conn", side_effect=OSError("gone")),
            patch.object(transport, "_close_conn", new=AsyncMock()),
            pytest.raises(TransportError),
        ):
            await transport.read_range("/scratch/jobs/1/out.txt", 0, 10)

    async def test_file_size_raises_transport_error(self, transport):
        with (
            patch.object(transport, "_get_conn", side_effect=OSError("gone")),
            patch.object(transport, "_close_conn", new=AsyncMock()),
            pytest.raises(TransportError),
        ):
            await transport.file_size("/scratch/jobs/1/out.txt")

    async def test_spawn_detached_raises_transport_error(self, transport):
        with (
            patch.object(transport, "_get_conn", side_effect=OSError("gone")),
            patch.object(transport, "_close_conn", new=AsyncMock()),
            pytest.raises(TransportError),
        ):
            await transport.spawn_detached(
                ".pypsa-app/.run.sh", job_id=JOB_ID, workdir="/scratch/jobs/1"
            )

    async def test_write_file_reconnects_once_then_succeeds(self, transport):
        written: dict[str, str] = {}
        makedirs_calls: list[tuple[str, dict]] = []

        class _SftpFile:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc_info):
                return False

            async def write(self, data: str) -> None:
                written["content"] = data

        class _SftpClient:
            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc_info):
                return False

            def open(self, path: str, mode: str):
                return _SftpFile()

            async def makedirs(self, path: str, **kwargs) -> None:
                # A real SFTPv3 makedirs raises plain SFTPFailure when the
                # parent already exists unless exist_ok=True is passed;
                # asserting the kwarg here would have caught the guard
                # that never fired on SFTPv3.
                makedirs_calls.append((path, kwargs))
                if not kwargs.get("exist_ok"):
                    raise AssertionError("parent already exists")

        mock_conn = MagicMock()
        mock_conn.start_sftp_client = MagicMock(return_value=_SftpClient())

        get_conn_calls = 0

        async def get_conn():
            nonlocal get_conn_calls
            get_conn_calls += 1
            if get_conn_calls == 1:
                raise OSError("stale connection")
            return mock_conn

        with (
            patch.object(transport, "_get_conn", side_effect=get_conn),
            patch.object(transport, "_close_conn", new=AsyncMock()),
        ):
            await transport.write_file("/scratch/jobs/1/out.txt", "hello")

        assert get_conn_calls == 2
        assert written["content"] == "hello"
        assert makedirs_calls == [("/scratch/jobs/1", {"exist_ok": True})]


class TestProxyJump:
    async def test_opens_tunnel_and_passes_it_to_connect(self):
        config = SSHConfig(
            host="hpc.example.com",
            user="testuser",
            proxy_jump="jump@bastion.example.com",
        )
        transport = SSHTransport(config)

        mock_tunnel = MagicMock()
        mock_conn = MagicMock()
        mock_conn.is_closed = MagicMock(return_value=False)

        connect_calls: list[tuple[tuple, dict]] = []
        call_index = 0

        async def mock_connect(*args, **kwargs):
            nonlocal call_index
            connect_calls.append((args, kwargs))
            call_index += 1
            return mock_tunnel if call_index == 1 else mock_conn

        with patch(
            "snakedispatch.transports.ssh.asyncssh.connect",
            side_effect=mock_connect,
        ):
            conn = await transport._get_conn()

        assert conn is mock_conn
        assert len(connect_calls) == 2
        first_args, first_kwargs = connect_calls[0]
        assert first_args == ("bastion.example.com",)
        assert first_kwargs["username"] == "jump"
        _, second_kwargs = connect_calls[1]
        assert second_kwargs["host"] == "hpc.example.com"
        assert second_kwargs["tunnel"] is mock_tunnel
