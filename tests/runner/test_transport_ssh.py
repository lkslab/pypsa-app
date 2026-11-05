"""`SshSession` against the fake ssh shim, not a real cluster."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import tempfile
from pathlib import Path

import pytest

from runner.errors import TransportError
from runner.transports.ssh import SshSession, SshTarget, ssh_control_root
from tests.support.slurm_shim import write_slurm_shims
from tests.support.waiting import async_wait_for

_MUX_NAME_RE = r"m[0-9a-f]{12}"


def _write_ssh_shim(path: Path, script: str) -> None:
    path.mkdir(parents=True, exist_ok=True)
    ssh_script = path / "ssh"
    ssh_script.write_text(script)
    ssh_script.chmod(0o755)


def make_target(**overrides: object) -> SshTarget:
    defaults: dict[str, object] = {
        "name": "hpc-a",
        "host": "hpc.example.com",
        "user": "runner",
        "key_path": "/keys/hpc",
        "known_hosts": "/keys/known_hosts",
    }
    defaults.update(overrides)
    return SshTarget(**defaults)  # type: ignore[arg-type]


def alias_target() -> SshTarget:
    """A target naming only its host, everything else left to ssh config."""
    return SshTarget(name="hpc-a", host="hpc.example.com")


def _failing_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> None:
    shim_dir = tmp_path / "one-off-shim"
    _write_ssh_shim(shim_dir, script)
    monkeypatch.setenv("PATH", f"{shim_dir}:{os.environ['PATH']}")


@pytest.fixture
def shimmed_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    shim_dir = write_slurm_shims(tmp_path / "shims")
    monkeypatch.setenv("PATH", f"{shim_dir}:{os.environ['PATH']}")
    return shim_dir


@pytest.fixture
def session(shimmed_path: Path, tmp_path: Path) -> SshSession:
    return SshSession(make_target(), tmp_path / "control")


def _mux_name(session: SshSession) -> str:
    (path,) = [
        o.removeprefix("ControlPath=")
        for o in session.ssh_options()
        if o.startswith("ControlPath=")
    ]
    return Path(path).name


class TestTarget:
    def test_login_is_user_at_host(self) -> None:
        assert make_target().login == "runner@hpc.example.com"

    def test_login_without_user_is_bare_host(self) -> None:
        assert alias_target().login == "hpc.example.com"


class TestOptions:
    def test_control_dir_created_on_construction(self, tmp_path: Path) -> None:
        control_dir = tmp_path / "control" / "nested"
        assert not control_dir.exists()

        SshSession(make_target(), control_dir)

        assert control_dir.is_dir()

    def test_alias_target_leaves_key_and_known_hosts_to_ssh(
        self, tmp_path: Path
    ) -> None:
        options = SshSession(alias_target(), tmp_path / "control").ssh_options()

        assert "-i" not in options
        assert not any(
            o.startswith(("UserKnownHostsFile=", "StrictHostKeyChecking="))
            for o in options
        )
        assert "BatchMode=yes" in options
        assert "ControlMaster=auto" in options
        assert "ControlPersist=600" in options
        assert any(o.startswith("ControlPath=") for o in options)

    def test_explicit_options_are_unchanged(self, tmp_path: Path) -> None:
        session = SshSession(make_target(), tmp_path / "control")

        assert session.ssh_options() == [
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            "-o",
            "UserKnownHostsFile=/keys/known_hosts",
            "-i",
            "/keys/hpc",
            "-o",
            "ControlMaster=auto",
            "-o",
            f"ControlPath={tmp_path / 'control'}/{_mux_name(session)}",
            "-o",
            "ControlPersist=600",
        ]

    def test_mux_name_is_m_plus_12_hex(self, tmp_path: Path) -> None:
        session = SshSession(make_target(), tmp_path / "control")
        assert re.fullmatch(_MUX_NAME_RE, _mux_name(session))

    def test_mux_name_is_stable_and_keyed_by_name_and_login(
        self, tmp_path: Path
    ) -> None:
        def name(**overrides: object) -> str:
            return _mux_name(SshSession(make_target(**overrides), tmp_path / "control"))

        assert name() == name()
        assert name() != name(host="other")
        assert name() != name(name="hpc-b")
        assert name() != name(user="someone-else")

    def test_mux_socket_path_fits_macos_sun_path_budget(self) -> None:
        """The ControlPath plus ssh's 17-char bind suffix fits macOS's 103 `sun_path` characters."""
        macos_tempdir = "/var/folders/xx/" + "x" * 31 + "/T"
        assert len(macos_tempdir) == 49

        session = SshSession(make_target(), Path("/tmp/control"))
        control_path = (
            f"{macos_tempdir}/pypsa-app-ssh-{os.getuid()}/{_mux_name(session)}"
        )

        ssh_bind_suffix_len = 17
        assert len(control_path) + ssh_bind_suffix_len <= 103


class TestRun:
    async def test_returns_stdout_of_shim_executed_command(
        self, session: SshSession
    ) -> None:
        result = await session.run("echo hello-from-remote")
        assert result.stdout.strip() == "hello-from-remote"
        assert result.exit_status == 0

    async def test_exit_255_raises_transport_error_with_stderr(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _failing_path(
            tmp_path,
            monkeypatch,
            "#!/bin/bash\necho 'Host key verification failed.' >&2\nexit 255\n",
        )
        session = SshSession(make_target(), tmp_path / "control")

        with pytest.raises(TransportError, match=r"Host key verification failed\."):
            await session.run("true")

    async def test_silent_exit_255_names_the_command(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _failing_path(tmp_path, monkeypatch, "#!/bin/bash\nexit 255\n")
        session = SshSession(make_target(), tmp_path / "control")

        with pytest.raises(TransportError, match=r"ssh failed \(exit 255\)"):
            await session.run("true")

    async def test_silent_nonzero_exit_names_the_command(
        self, session: SshSession
    ) -> None:
        with pytest.raises(TransportError, match=r"ssh failed \(exit 7\)"):
            await session.run("exit 7")

    async def test_cancellation_kills_the_child(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        pid_file = tmp_path / "child.pid"
        _failing_path(
            tmp_path,
            monkeypatch,
            f"#!/bin/bash\necho $$ > {pid_file}\nexec sleep 30\n",
        )
        session = SshSession(make_target(), tmp_path / "control")
        task = asyncio.ensure_future(session.run("true"))
        await async_wait_for(
            lambda: (pid_file.exists() and pid_file.read_text().strip()) or None,
            timeout=15.0,
            interval=0.05,
            message="child pid file never appeared",
        )
        pid = int(pid_file.read_text())

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)

    async def test_check_false_returns_nonzero_result(
        self, session: SshSession
    ) -> None:
        result = await session.run("exit 7", check=False)
        assert result.exit_status == 7

    async def test_check_raises_on_nonzero_exit(self, session: SshSession) -> None:
        with pytest.raises(TransportError):
            await session.run("exit 7")

    async def test_stdin_reaches_the_remote_command(self, session: SshSession) -> None:
        result = await session.run("cat", stdin=b"piped-in")
        assert result.stdout == "piped-in"

    async def test_timeout_kills_and_raises_transport_error(
        self, session: SshSession
    ) -> None:
        with pytest.raises(TransportError):
            await session.run("sleep 5", timeout=0.2)


class TestFileSize:
    async def test_returns_byte_length(
        self, session: SshSession, tmp_path: Path
    ) -> None:
        remote_file = tmp_path / "remote.txt"
        remote_file.write_text("hello world")

        assert await session.file_size(str(remote_file)) == len(b"hello world")

    async def test_missing_file_is_none(
        self, session: SshSession, tmp_path: Path
    ) -> None:
        assert await session.file_size(str(tmp_path / "nope.txt")) is None

    async def test_directory_is_none(self, session: SshSession, tmp_path: Path) -> None:
        assert await session.file_size(str(tmp_path)) is None

    async def test_transport_failure_raises(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _failing_path(
            tmp_path,
            monkeypatch,
            "#!/bin/bash\necho 'Host key verification failed.' >&2\nexit 255\n",
        )
        session = SshSession(make_target(), tmp_path / "control")

        with pytest.raises(TransportError, match=r"Host key verification failed\."):
            await session.file_size("/some/remote/path")

    async def test_garbled_stat_output_raises_value_error(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _failing_path(tmp_path, monkeypatch, "#!/bin/bash\necho 'not-a-number'\n")
        session = SshSession(make_target(), tmp_path / "control")

        with pytest.raises(ValueError, match="not-a-number"):
            await session.file_size("/some/remote/path")


class TestReadRange:
    async def test_exact_bytes_across_multibyte_boundary(
        self, session: SshSession, tmp_path: Path
    ) -> None:
        remote_file = tmp_path / "remote.bin"
        content = "hello wörld 😀 goodbye".encode()
        remote_file.write_bytes(content)
        offset = content.index("ö".encode()) + 1

        result = await session.read_range(str(remote_file), offset, 5)

        assert result == content[offset : offset + 5]

    async def test_past_end_is_empty(self, session: SshSession, tmp_path: Path) -> None:
        remote_file = tmp_path / "remote.txt"
        remote_file.write_text("short")

        assert await session.read_range(str(remote_file), 1000, 10) == b""

    async def test_missing_file_is_empty(
        self, session: SshSession, tmp_path: Path
    ) -> None:
        assert await session.read_range(str(tmp_path / "nope.txt"), 0, 10) == b""

    async def test_transport_failure_raises(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _failing_path(
            tmp_path,
            monkeypatch,
            "#!/bin/bash\necho 'Host key verification failed.' >&2\nexit 255\n",
        )
        session = SshSession(make_target(), tmp_path / "control")

        with pytest.raises(TransportError, match=r"Host key verification failed\."):
            await session.read_range("/some/remote/path", 0, 10)


@pytest.mark.skipif(shutil.which("rsync") is None, reason="needs rsync")
async def test_rsync_copies_directory_keeping_mtimes(
    session: SshSession, tmp_path: Path
) -> None:
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.txt").write_text("content-a")
    (src / "sub").mkdir()
    (src / "sub" / "b.txt").write_text("content-b")
    old_mtime = 1_600_000_000
    for f in [src / "a.txt", src / "sub" / "b.txt"]:
        os.utime(f, (old_mtime, old_mtime))
    dest = tmp_path / "dest"

    result = await session.rsync(
        ["-a", f"{src}/", f"{session.target.login}:{dest}/"], timeout=30
    )

    assert result.exit_status == 0
    assert (dest / "a.txt").read_text() == "content-a"
    assert (dest / "sub" / "b.txt").read_text() == "content-b"
    assert int((dest / "a.txt").stat().st_mtime) == old_mtime
    assert int((dest / "sub" / "b.txt").stat().st_mtime) == old_mtime


class TestControlRoot:
    def test_is_a_per_uid_directory_under_tempdir(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
        assert ssh_control_root() == tmp_path / f"pypsa-app-ssh-{os.getuid()}"

    def test_refuses_a_planted_symlink(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        (tmp_path / f"pypsa-app-ssh-{os.getuid()}").symlink_to(elsewhere)

        with pytest.raises(TransportError):
            ssh_control_root()

    def test_refuses_a_dangling_symlink(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
        (tmp_path / f"pypsa-app-ssh-{os.getuid()}").symlink_to(tmp_path / "gone")

        with pytest.raises(TransportError):
            ssh_control_root()

    def test_refuses_a_foreign_uid_directory(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
        (tmp_path / f"pypsa-app-ssh-{os.getuid()}").mkdir()
        real_lstat = os.lstat

        def foreign(path: object, *a: object, **k: object) -> os.stat_result:
            st = real_lstat(path, *a, **k)
            values = list(st)
            values[4] = st.st_uid + 1
            return os.stat_result(values)

        monkeypatch.setattr(os, "lstat", foreign)

        with pytest.raises(TransportError, match="owned by uid"):
            ssh_control_root()
