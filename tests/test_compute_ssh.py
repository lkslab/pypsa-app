"""`SshSession`: the ControlMaster ssh/rsync transport, against the fake ssh
shim in `tests/helpers/slurm_shim.py` rather than a real cluster.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from pypsa_app.backend.services.runs.backends_file import SlurmSshBackendSpec
from pypsa_app.backend.services.runs.compute import ComputeError
from pypsa_app.backend.services.runs.compute import ssh as ssh_module
from pypsa_app.backend.services.runs.compute.ssh import SshSession
from tests.helpers.slurm_shim import write_slurm_shims


def _write_ssh_shim(path: Path, script: str) -> None:
    path.mkdir(parents=True, exist_ok=True)
    ssh_script = path / "ssh"
    ssh_script.write_text(script)
    ssh_script.chmod(0o755)


def make_spec(**overrides: object) -> SlurmSshBackendSpec:
    defaults: dict[str, object] = {
        "name": "hpc-a",
        "type": "slurm-ssh",
        "host": "hpc.example.com",
        "user": "runner",
        "key_path": "/keys/hpc",
        "known_hosts": "/keys/known_hosts",
        "remote_root": "/scratch/runner",
    }
    defaults.update(overrides)
    return SlurmSshBackendSpec.model_validate(defaults)


def alias_spec() -> SlurmSshBackendSpec:
    """An entry naming only its host, everything else left to ssh config."""
    return SlurmSshBackendSpec.model_validate(
        {"name": "hpc-a", "type": "slurm-ssh", "host": "hpc.example.com"}
    )


@pytest.fixture
def shimmed_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    shim_dir = write_slurm_shims(tmp_path / "shims")
    monkeypatch.setenv("PATH", f"{shim_dir}:{os.environ['PATH']}")
    return shim_dir


@pytest.fixture
def session(shimmed_path: Path, tmp_path: Path) -> SshSession:
    return SshSession(make_spec(), tmp_path / "control")


def test_control_dir_created_on_construction(
    tmp_path: Path, shimmed_path: Path
) -> None:
    control_dir = tmp_path / "control" / "nested"
    assert not control_dir.exists()

    SshSession(make_spec(), control_dir)

    assert control_dir.is_dir()


def test_target_is_user_at_host() -> None:
    session = SshSession(make_spec(user="runner", host="hpc.example.com"), Path("/tmp"))
    assert session.target == "runner@hpc.example.com"


def test_alias_spec_target_is_bare_host() -> None:
    assert SshSession(alias_spec(), Path("/tmp")).target == "hpc.example.com"


def test_alias_spec_leaves_key_and_known_hosts_to_ssh(tmp_path: Path) -> None:
    options = SshSession(alias_spec(), tmp_path / "control").ssh_options()

    assert "-i" not in options
    assert not any(
        o.startswith(("UserKnownHostsFile=", "StrictHostKeyChecking=")) for o in options
    )
    assert "BatchMode=yes" in options
    assert "ControlMaster=auto" in options
    assert "ControlPersist=600" in options
    assert any(o.startswith("ControlPath=") for o in options)


def test_explicit_spec_options_are_unchanged(tmp_path: Path) -> None:
    session = SshSession(make_spec(), tmp_path / "control")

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
        f"ControlPath={tmp_path / 'control'}/{session._mux_name()}",
        "-o",
        "ControlPersist=600",
    ]


def test_run_returns_stdout_of_shim_executed_command(session: SshSession) -> None:
    result = session.run("echo hello-from-remote")
    assert result.stdout.strip() == "hello-from-remote"
    assert result.returncode == 0


def test_run_exit_255_raises_compute_error_503(session: SshSession) -> None:
    with pytest.raises(ComputeError) as exc_info:
        session.run("exit 255")
    assert exc_info.value.status_code == 503


def test_run_with_check_false_returns_nonzero_result(session: SshSession) -> None:
    result = session.run("exit 7", check=False)
    assert result.returncode == 7


def test_file_size_returns_byte_length(session: SshSession, tmp_path: Path) -> None:
    remote_file = tmp_path / "remote.txt"
    remote_file.write_text("hello world")

    assert session.file_size(str(remote_file)) == len(b"hello world")


def test_file_size_returns_none_for_missing_file(
    session: SshSession, tmp_path: Path
) -> None:
    assert session.file_size(str(tmp_path / "does-not-exist.txt")) is None


def test_read_range_returns_exact_bytes_across_multibyte_boundary(
    session: SshSession, tmp_path: Path
) -> None:
    remote_file = tmp_path / "remote.bin"
    content = "hello wörld 😀 goodbye".encode()
    remote_file.write_bytes(content)

    # Pick an offset that lands inside the multi-byte "ö" sequence.
    oe_index = content.index("ö".encode())
    offset = oe_index + 1
    limit = 5

    result = session.read_range(str(remote_file), offset, limit)

    assert result == content[offset : offset + limit]


def test_read_range_past_end_returns_empty_bytes(
    session: SshSession, tmp_path: Path
) -> None:
    remote_file = tmp_path / "remote.txt"
    remote_file.write_text("short")

    assert session.read_range(str(remote_file), 1000, 10) == b""


def test_read_range_missing_file_returns_empty_bytes(
    session: SshSession, tmp_path: Path
) -> None:
    assert session.read_range(str(tmp_path / "nope.txt"), 0, 10) == b""


def test_probe_true_when_shim_reachable(session: SshSession) -> None:
    assert session.probe() is True


def test_probe_false_when_ssh_not_on_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty_path = tmp_path / "empty-path"
    empty_path.mkdir()
    monkeypatch.setenv("PATH", str(empty_path))

    session = SshSession(make_spec(), tmp_path / "control")

    assert session.probe() is False


def test_rsync_copies_directory_keeping_mtimes(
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

    result = session.rsync(["-a", f"{src}/", f"{session.target}:{dest}/"], timeout=30)

    assert result.ok
    assert (dest / "a.txt").read_text() == "content-a"
    assert (dest / "sub" / "b.txt").read_text() == "content-b"
    assert int((dest / "a.txt").stat().st_mtime) == old_mtime
    assert int((dest / "sub" / "b.txt").stat().st_mtime) == old_mtime


def test_probe_false_on_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slow_dir = tmp_path / "slow-shim"
    _write_ssh_shim(slow_dir, "#!/bin/bash\nsleep 5\n")
    monkeypatch.setenv("PATH", f"{slow_dir}:{os.environ['PATH']}")
    monkeypatch.setattr(ssh_module, "PROBE_TIMEOUT", 0.2)

    session = SshSession(make_spec(), tmp_path / "control")

    assert session.probe() is False


def test_file_size_raises_on_ssh_transport_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing_dir = tmp_path / "failing-shim"
    _write_ssh_shim(
        failing_dir,
        "#!/bin/bash\necho 'Host key verification failed.' >&2\nexit 255\n",
    )
    monkeypatch.setenv("PATH", f"{failing_dir}:{os.environ['PATH']}")

    session = SshSession(make_spec(), tmp_path / "control")

    with pytest.raises(ComputeError) as exc_info:
        session.file_size("/some/remote/path")

    assert exc_info.value.status_code == 503
    assert "Host key verification failed." in str(exc_info.value)


def test_read_range_raises_on_ssh_transport_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failing_dir = tmp_path / "failing-shim"
    _write_ssh_shim(
        failing_dir,
        "#!/bin/bash\necho 'Host key verification failed.' >&2\nexit 255\n",
    )
    monkeypatch.setenv("PATH", f"{failing_dir}:{os.environ['PATH']}")

    session = SshSession(make_spec(), tmp_path / "control")

    with pytest.raises(ComputeError) as exc_info:
        session.read_range("/some/remote/path", 0, 10)

    assert exc_info.value.status_code == 503
    assert "Host key verification failed." in str(exc_info.value)


def test_file_size_raises_on_unparseable_stat_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    garbled_dir = tmp_path / "garbled-shim"
    _write_ssh_shim(garbled_dir, "#!/bin/bash\necho 'not-a-number'\nexit 0\n")
    monkeypatch.setenv("PATH", f"{garbled_dir}:{os.environ['PATH']}")

    session = SshSession(make_spec(), tmp_path / "control")

    with pytest.raises(ValueError, match="not-a-number"):
        session.file_size("/some/remote/path")
