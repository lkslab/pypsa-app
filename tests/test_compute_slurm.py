"""`SlurmSshComputeBackend` behavior the shared contract suite (parametrized
across every `ComputeBackend`) never exercises -- what `create` actually
pushes into the mirror and where it runs pixi, heartbeat-derived state
including staleness, `cancel`'s scancel call, and `delete`'s two-sided
cleanup.

Runs against the fake `ssh`/`scancel`/`squeue`/`sinfo` shim
(`tests/helpers/slurm_shim.py`), never a real cluster.
"""

from __future__ import annotations

import getpass
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.process.command import CommandResult
from pypsa_app.backend.services.runs.backends_file import SlurmSshBackendSpec
from pypsa_app.backend.services.runs.compute import ComputeError, slurm_ssh
from pypsa_app.backend.services.runs.compute.slurm_env import pixi_binary_path
from pypsa_app.backend.services.runs.compute.slurm_ssh import (
    HEARTBEAT_STALE,
    REASON_PROFILE_INVALID,
    REASON_PROFILE_MISSING,
    SlurmSshComputeBackend,
    _ssh_control_root,
)
from pypsa_app.backend.services.runs.compute.ssh import SshSession
from pypsa_app.backend.settings import settings
from runner import control
from runner.models import JobCreate
from runner.plugin import plugin_files
from tests.helpers.git import git
from tests.helpers.slurm_shim import write_slurm_profile, write_slurm_shims
from tests.runner.fakes import write_fake_pixi

if TYPE_CHECKING:
    from collections.abc import Callable

    from runner.models import JobStatusResponse

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)

JOB_ID = "job-1"


def _rsync_is_gnu() -> bool:
    """Whether the `rsync` on `PATH` is GNU rsync, whose `-vv` "is newer"
    wording `_SKIPPED_PATH_RE` parses (macOS ships a BSD/openrsync build
    that phrases the same skip differently)."""
    result = subprocess.run(
        ["rsync", "--version"], capture_output=True, text=True, check=False
    )
    first_line = result.stdout.splitlines()[0] if result.stdout else ""
    return first_line.startswith("rsync  version")


def _init_git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    git("init", cwd=path)
    (path / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    (path / "pixi.lock").write_text("version: 6\n")
    git("add", "-A", cwd=path)
    git("commit", "-m", "initial", cwd=path)


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    wd = tmp_path / "workdir"
    _init_git_repo(wd)
    return wd


@pytest.fixture
def shim_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = write_slurm_shims(tmp_path / "shims")
    monkeypatch.setenv("PATH", f"{directory}:{os.environ['PATH']}")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    write_slurm_profile(tmp_path / "xdg")
    return directory


@pytest.fixture
def make_backend(
    shim_dir: Path, tmp_path: Path
) -> Callable[..., SlurmSshComputeBackend]:
    def _make(
        *,
        symlinked_root: bool = False,
        alias_only: bool = False,
        **pixi_kwargs: object,
    ) -> SlurmSshComputeBackend:
        remote_root = tmp_path / "remote"
        if symlinked_root:
            (tmp_path / "real-remote").mkdir()
            remote_root.symlink_to(tmp_path / "real-remote")
        pixi_dir = Path(pixi_binary_path(str(remote_root))).parent
        pixi_dir.mkdir(parents=True, exist_ok=True)
        write_fake_pixi(pixi_dir, **pixi_kwargs)
        fields: dict[str, object] = {
            "name": "cluster",
            "type": "slurm-ssh",
            "host": "cluster",
            "remote_root": str(remote_root),
        }
        if not alias_only:
            key_path = tmp_path / "id_ed25519"
            known_hosts = tmp_path / "known_hosts"
            key_path.touch()
            known_hosts.touch()
            fields |= {
                "user": "u",
                "key_path": str(key_path),
                "known_hosts": str(known_hosts),
            }
        spec = SlurmSshBackendSpec.model_validate(fields)
        session = SshSession(spec, tmp_path / "ssh")
        return SlurmSshComputeBackend(spec, session)

    return _make


_MUX_NAME_RE = re.compile(r"^m[0-9a-f]{12}$")


def _make_spec(tmp_path: Path, **overrides: object) -> SlurmSshBackendSpec:
    key_path = tmp_path / "id_ed25519"
    known_hosts = tmp_path / "known_hosts"
    key_path.touch(exist_ok=True)
    known_hosts.touch(exist_ok=True)
    defaults: dict[str, object] = {
        "name": "cluster",
        "type": "slurm-ssh",
        "host": "cluster",
        "user": "u",
        "key_path": str(key_path),
        "known_hosts": str(known_hosts),
        "remote_root": str(tmp_path / "remote"),
    }
    defaults.update(overrides)
    return SlurmSshBackendSpec(**defaults)


def _control_path(backend: SlurmSshComputeBackend) -> str:
    option = next(
        option
        for option in backend._session.ssh_options()
        if option.startswith("ControlPath=")
    )
    return option.removeprefix("ControlPath=")


def test_from_spec_keeps_the_control_dir_off_the_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`from_spec`'s control dir sits directly under this process's own
    per-uid temp dir, never the app's data dir and never a per-backend
    subdirectory (the name lives in the socket filename's digest instead,
    so the path length does not grow with it), and its socket filename is a
    short digest of the backend's name and target rather than a fixed name
    or `%C`.
    """
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    spec = _make_spec(tmp_path)

    backend = SlurmSshComputeBackend.from_spec(spec)

    control_dir = backend._session._control_dir
    assert not str(control_dir).startswith(str(settings.data_dir_path))
    assert control_dir == tmp_path / f"pypsa-app-ssh-{os.getuid()}"
    control_path = _control_path(backend)
    socket_name = control_path.removeprefix(f"{control_dir}/")
    assert control_path == f"{control_dir}/{socket_name}"
    assert _MUX_NAME_RE.match(socket_name)


def test_mux_socket_name_is_stable_and_keyed_by_target(tmp_path: Path) -> None:
    """The same spec always yields the same socket name, but a spec that
    differs only in `host` yields a different one -- the identity guard
    `%C` used to provide, restored without `%C`'s own length cost.
    """
    session_a = SshSession(_make_spec(tmp_path), tmp_path / "control")
    session_b = SshSession(_make_spec(tmp_path), tmp_path / "control")
    session_other_host = SshSession(
        _make_spec(tmp_path, host="other"), tmp_path / "control"
    )

    assert session_a._mux_name() == session_b._mux_name()
    assert session_a._mux_name() != session_other_host._mux_name()


def test_mux_socket_path_fits_macos_sun_path_budget() -> None:
    """The full ControlPath, plus the 17-char `.<16 random>` suffix ssh
    appends while binding the socket, must stay within macOS's 104-byte
    `sun_path` (103 usable characters plus a NUL). Computed with a literal
    49-char stand-in for a real macOS per-user tempdir
    (`/var/folders/xx/xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx/T`), not this host's own
    `tempfile.gettempdir()`, so the assertion holds regardless of where the
    suite runs.
    """
    macos_tempdir = "/var/folders/xx/" + "x" * 31 + "/T"
    assert len(macos_tempdir) == 49

    session = SshSession(_make_spec(Path("/tmp")), Path("/tmp/control"))
    control_dir = Path(macos_tempdir) / f"pypsa-app-ssh-{os.getuid()}"
    control_path = f"{control_dir}/{session._mux_name()}"

    ssh_bind_suffix_len = 17  # ssh's own ".<16 random>" temp suffix
    assert len(control_path) + ssh_bind_suffix_len <= 103


def test_ssh_control_root_refuses_a_planted_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A symlink-to-directory control root, planted before this process ever
    runs, fails the post-`mkdir` `lstat` check rather than being silently
    followed.
    """
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    root = tmp_path / f"pypsa-app-ssh-{os.getuid()}"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    root.symlink_to(elsewhere)

    with pytest.raises(ComputeError):
        _ssh_control_root()


def test_ssh_control_root_refuses_a_dangling_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A dangling symlink control root fails `mkdir(exist_ok=True)` itself,
    as a raw `FileExistsError`; that must still surface as the domain
    refusal, not escape uncaught.
    """
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    root = tmp_path / f"pypsa-app-ssh-{os.getuid()}"
    root.symlink_to(tmp_path / "does-not-exist")

    with pytest.raises(ComputeError):
        _ssh_control_root()


def _wait_for_exit(
    backend: SlurmSshComputeBackend,
    job_id: str,
    workdir: str,
    *,
    timeout_s: float = 10.0,
) -> JobStatusResponse:
    status = backend.status(job_id, workdir)
    elapsed = 0.0
    while status.state != "exited" and elapsed < timeout_s:
        time.sleep(0.1)
        elapsed += 0.1
        status = backend.status(job_id, workdir)
    assert status.state == "exited", f"job never exited in time: {status}"
    return status


_MIRROR_SUFFIX_RE = re.compile(r"^-[0-9a-f]{8}$")


def test_mirror_is_the_workdir_basename_plus_a_digest(
    make_backend: Callable[..., SlurmSshComputeBackend], tmp_path: Path
) -> None:
    backend = make_backend()
    prefix = f"{tmp_path / 'remote'}/study"

    mirror = backend.mirror(str(tmp_path / "a" / "study"))

    assert mirror.startswith(prefix)
    assert _MIRROR_SUFFIX_RE.match(mirror.removeprefix(prefix))


def test_same_named_workdirs_get_different_mirrors(
    make_backend: Callable[..., SlurmSshComputeBackend], tmp_path: Path
) -> None:
    backend = make_backend()

    assert backend.mirror(str(tmp_path / "a" / "study")) != backend.mirror(
        str(tmp_path / "b" / "study")
    )


def test_one_workdir_maps_to_one_mirror_across_calls_and_instances(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    first, second = make_backend(), make_backend()

    assert first.mirror(str(workdir)) == first.mirror(str(workdir))
    assert first.mirror(str(workdir)) == second.mirror(str(workdir))


def test_tilde_remote_root_resolves_once_against_the_login_nodes_home(
    shim_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    spec = _make_spec(tmp_path, remote_root="~/remote")
    backend = SlurmSshComputeBackend(spec, SshSession(spec, tmp_path / "ssh"))

    first = backend.mirror(str(tmp_path / "a" / "study"))
    second = backend.mirror(str(tmp_path / "a" / "study"))

    assert first == second
    assert first.startswith(f"{tmp_path / 'remote'}/study-")
    assert backend.pixi_path == pixi_binary_path(str(tmp_path / "remote"))
    calls = (shim_dir / "calls.log").read_text().splitlines()
    assert calls.count('ssh printf %s "$HOME"') == 1


def test_tilde_pixi_cache_dir_resolves_the_same_way(
    shim_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    spec = _make_spec(tmp_path, pixi_cache_dir="~/.cache/pixi")
    backend = SlurmSshComputeBackend(spec, SshSession(spec, tmp_path / "ssh"))

    assert backend.pixi_cache_dir == f"{tmp_path}/.cache/pixi"


def test_home_resolution_failure_is_a_500_naming_the_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = tmp_path / "broken-shim"
    broken.mkdir()
    (broken / "ssh").write_text("#!/bin/bash\nexit 1\n")
    (broken / "ssh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{broken}:{os.environ['PATH']}")
    spec = _make_spec(tmp_path, remote_root="~/remote")
    backend = SlurmSshComputeBackend(spec, SshSession(spec, tmp_path / "ssh"))

    with pytest.raises(ComputeError) as exc:
        _ = backend.remote_root

    assert exc.value.status_code == 500
    assert "cluster" in exc.value.detail


def test_create_pushes_the_snakefile_and_runs_pixi_in_the_mirror(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    backend = make_backend(lines=["ran-in-mirror"], sleep=0.1)

    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    final = _wait_for_exit(backend, JOB_ID, str(workdir))

    mirror = Path(backend.mirror(str(workdir)))
    assert (mirror / "Snakefile").read_text() == (workdir / "Snakefile").read_text()
    assert final.exit_code == 0
    tail = backend.tail(JOB_ID, str(workdir), "console", 0)
    assert "ran-in-mirror" in tail.data


def test_create_stages_the_plugin_package_in_the_hub_control_dir(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    backend = make_backend(sleep=0.1)

    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    hctl = Path(control.control_dir(str(workdir), JOB_ID))
    for relpath, text in plugin_files().items():
        assert (hctl / control.PLUGIN_DIR / relpath).read_text() == text


def test_status_is_running_while_heartbeat_is_fresh_then_exited_with_code(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    backend = make_backend(sleep=2.0, exit_code=3)

    status = backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    assert status.state == "running"

    final = _wait_for_exit(backend, JOB_ID, str(workdir))
    assert final.exit_code == 3


def test_stale_heartbeat_reports_exited_with_no_code(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    backend = make_backend(sleep=30.0)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])

    mirror = Path(backend.mirror(str(workdir)))
    heartbeat = (
        mirror / control.APP_DIR / control.RUNS_DIR / JOB_ID / control.HEARTBEAT_FILE
    )
    stale_time = time.time() - HEARTBEAT_STALE - 5
    os.utime(heartbeat, (stale_time, stale_time))

    status = backend.status(JOB_ID, str(workdir))

    assert status.state == "exited"
    assert status.exit_code is None
    backend.cancel(JOB_ID, str(workdir))


def test_cancel_logs_scancel_for_ids_matching_the_mirror(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    shim_dir: Path,
) -> None:
    backend = make_backend(sleep=30.0)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    mirror = backend.mirror(str(workdir))
    (shim_dir / "squeue.txt").write_text(f"12345 {mirror}\n67890 /some/other/dir\n")

    result = backend.cancel(JOB_ID, str(workdir))

    assert result.state == "exited"
    assert result.exit_code is None
    calls = (shim_dir / "calls.log").read_text()
    assert "scancel 12345" in calls
    assert "67890" not in calls


def test_cancel_asks_squeue_for_the_configured_user(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    shim_dir: Path,
) -> None:
    backend = make_backend(sleep=30.0)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])

    backend.cancel(JOB_ID, str(workdir))

    assert "squeue --user=u " in (shim_dir / "calls.log").read_text()


def test_cancel_without_a_user_asks_squeue_for_the_login_nodes_user(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    shim_dir: Path,
) -> None:
    backend = make_backend(sleep=30.0, alias_only=True)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])

    backend.cancel(JOB_ID, str(workdir))

    # The shim runs the remote command locally, so "$USER" is this process's.
    local_user = os.environ.get("USER") or getpass.getuser()
    assert f"squeue --user={local_user} " in (shim_dir / "calls.log").read_text()


def test_cancel_matches_the_resolved_workdir_under_a_symlinked_root(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    shim_dir: Path,
) -> None:
    backend = make_backend(sleep=30.0, symlinked_root=True)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    resolved = os.path.realpath(backend.mirror(str(workdir)))
    assert resolved != backend.mirror(str(workdir))
    (shim_dir / "squeue.txt").write_text(f"12345 {resolved}\n")

    backend.cancel(JOB_ID, str(workdir))

    assert "scancel 12345" in (shim_dir / "calls.log").read_text()


def test_delete_removes_remote_and_hub_control_dirs(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    backend.delete(JOB_ID, str(workdir))

    mirror = Path(backend.mirror(str(workdir)))
    assert not (mirror / control.APP_DIR / control.RUNS_DIR / JOB_ID).exists()
    assert not (workdir / control.APP_DIR / control.RUNS_DIR / JOB_ID).exists()


def test_health_is_degraded_not_raised_when_sinfo_fails(
    make_backend: Callable[..., SlurmSshComputeBackend],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stalled `slurmctld` (a `sinfo` timeout, surfacing as `ComputeError`
    from `SshSession.run`) must degrade `health()`, not escape it -- the run
    flow's own `_backend_runtime` calls this and must not blow up over it.
    """
    backend = make_backend()
    original_run = backend._session.run

    def _flaky_run(command: str, **kwargs: object) -> CommandResult:
        if command == "sinfo":
            raise ComputeError(504, "sinfo timed out")
        return original_run(command, **kwargs)

    monkeypatch.setattr(backend._session, "run", _flaky_run)

    health = backend.health()

    assert health.status == "degraded"
    assert health.transport is True
    assert health.runtime == "slurm"


def test_health_is_ok_without_detail_over_the_shim(
    make_backend: Callable[..., SlurmSshComputeBackend],
) -> None:
    health = make_backend().health()

    assert health.status == "ok"
    assert health.transport is True
    assert health.detail is None


def test_health_carries_the_ssh_error_when_the_transport_fails(
    make_backend: Callable[..., SlurmSshComputeBackend],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = make_backend()
    failing = tmp_path / "failing-ssh"
    failing.mkdir()
    (failing / "ssh").write_text(
        "#!/bin/bash\necho 'Host key verification failed.' >&2\nexit 255\n"
    )
    (failing / "ssh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{failing}:{os.environ['PATH']}")

    health = backend.health()

    assert health.status == "degraded"
    assert health.transport is False
    assert health.detail == "Host key verification failed."


def test_health_degrades_with_the_timeout_when_ssh_hangs(
    make_backend: Callable[..., SlurmSshComputeBackend],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = make_backend()
    slow = tmp_path / "slow-ssh"
    slow.mkdir()
    (slow / "ssh").write_text("#!/bin/bash\nsleep 5\n")
    (slow / "ssh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{slow}:{os.environ['PATH']}")
    monkeypatch.setattr(slurm_ssh, "PROBE_TIMEOUT", 0.2)

    health = backend.health()

    assert health.status == "degraded"
    assert health.transport is False
    assert "timed out" in (health.detail or "")


def test_health_carries_the_sinfo_error_when_slurm_does_not_answer(
    make_backend: Callable[..., SlurmSshComputeBackend],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = make_backend()
    failing = tmp_path / "failing-sinfo"
    failing.mkdir()
    (failing / "sinfo").write_text(
        "#!/bin/bash\necho 'slurm_load_partitions: Unable to contact slurm"
        " controller' >&2\nexit 1\n"
    )
    (failing / "sinfo").chmod(0o755)
    monkeypatch.setenv("PATH", f"{failing}:{os.environ['PATH']}")

    health = backend.health()

    assert health.status == "degraded"
    assert health.transport is True
    assert "Unable to contact slurm controller" in (health.detail or "")


def test_cancel_raises_on_an_ssh_transport_failure_instead_of_declaring_dead(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An ssh transport failure (exit 255) mid-`cancel` must surface as a 503,
    never be read as "the process group is gone" -- that would touch the
    cancelled marker and report `exited` while the controller keeps running.
    """
    backend = make_backend(sleep=30.0)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    original_run = backend._session.run

    def _flaky_run(command: str, **kwargs: object) -> CommandResult:
        if "squeue" in command:
            return CommandResult(
                argv=("ssh",),
                returncode=255,
                stdout="",
                stderr="Host key verification failed.",
            )
        return original_run(command, **kwargs)

    monkeypatch.setattr(backend._session, "run", _flaky_run)

    with pytest.raises(ComputeError) as exc_info:
        backend.cancel(JOB_ID, str(workdir))
    assert exc_info.value.status_code == 503

    monkeypatch.setattr(backend._session, "run", original_run)
    backend.cancel(JOB_ID, str(workdir))


def test_create_propagates_a_transport_failure_from_the_sibling_check(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transport failure probing a sibling's status must abort `create`
    outright, not be swallowed as "skip this sibling" -- proceeding could run
    `rsync --delete` over a mirror the (unreachable, possibly still live)
    sibling is writing to.
    """
    backend = make_backend(sleep=30.0)
    backend.create("sibling-a", JobCreate(workdir_path=str(workdir)), [])
    original_run = backend._session.run

    def _flaky_run(command: str, **kwargs: object) -> CommandResult:
        if "sibling-a" in command:
            return CommandResult(
                argv=("ssh",),
                returncode=255,
                stdout="",
                stderr="Host key verification failed.",
            )
        return original_run(command, **kwargs)

    monkeypatch.setattr(backend._session, "run", _flaky_run)

    with pytest.raises(ComputeError) as exc_info:
        backend.create("job-2", JobCreate(workdir_path=str(workdir)), [])
    assert exc_info.value.status_code == 503

    monkeypatch.setattr(backend._session, "run", original_run)
    backend.cancel("sibling-a", str(workdir))


def test_create_propagates_a_transport_failure_from_the_sibling_listing(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A transport failure on the sibling-listing `find` itself (not just a
    named sibling's status probe) must also abort `create` -- `check=False`
    there means a bare non-zero return is silently read as "no siblings",
    which would let `rsync --delete` run blind over a mirror a live sibling
    might still be writing to.
    """
    backend = make_backend(sleep=30.0)
    backend.create("sibling-a", JobCreate(workdir_path=str(workdir)), [])
    original_run = backend._session.run

    def _flaky_run(command: str, **kwargs: object) -> CommandResult:
        if "-mindepth 1 -maxdepth 1 -type d" in command:
            return CommandResult(
                argv=("ssh",),
                returncode=255,
                stdout="",
                stderr="Host key verification failed.",
            )
        return original_run(command, **kwargs)

    monkeypatch.setattr(backend._session, "run", _flaky_run)

    with pytest.raises(ComputeError) as exc_info:
        backend.create("job-2", JobCreate(workdir_path=str(workdir)), [])
    assert exc_info.value.status_code == 503

    monkeypatch.setattr(backend._session, "run", original_run)
    backend.cancel("sibling-a", str(workdir))


def test_hub_deletions_propagate_to_the_mirror_on_push(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    """`create`'s push runs with `--delete`, so a file removed from the hub
    since a previous run on this workdir must vanish from the mirror too,
    not linger as a stale copy a later `collect` could pull back. Each
    `create` needs its own job id, and the previous one must have already
    exited, or `_check_no_live_siblings` refuses the new one with 409."""
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    stale = workdir / "stale.txt"
    stale.write_text("to be deleted")
    backend.create("job-2", JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, "job-2", str(workdir))

    mirror = Path(backend.mirror(str(workdir)))
    assert (mirror / "stale.txt").exists()

    stale.unlink()
    backend.create("job-3", JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, "job-3", str(workdir))

    assert not (mirror / "stale.txt").exists()


def test_push_keeps_mirror_content_under_the_runs_keep_patterns(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    """`keep` patterns survive the push's `--delete`, other hub deletions do not."""
    keep = ["/data/", "/.snakemake/"]
    backend = make_backend(sleep=0.1)
    (workdir / "gone.txt").write_text("hub")
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), keep)
    _wait_for_exit(backend, JOB_ID, str(workdir))
    mirror = Path(backend.mirror(str(workdir)))
    (mirror / "data").mkdir()
    (mirror / "data" / "download.csv").write_text("cluster-only")
    (mirror / ".snakemake" / "metadata").mkdir(parents=True)
    (mirror / ".snakemake" / "metadata" / "abc").write_text("meta")
    (mirror / ".snakemake" / "incomplete").mkdir()
    (mirror / ".snakemake" / "incomplete" / "marker").write_text("partial")
    (mirror / "results").mkdir(exist_ok=True)
    (mirror / "results" / "out.txt").write_text("result")
    backend.collect(JOB_ID, str(workdir), ["/results/**"])
    (workdir / "gone.txt").unlink()

    backend.create("job-2", JobCreate(workdir_path=str(workdir)), keep)
    _wait_for_exit(backend, "job-2", str(workdir))

    assert (mirror / "data" / "download.csv").read_text() == "cluster-only"
    assert (mirror / ".snakemake" / "metadata" / "abc").read_text() == "meta"
    assert (mirror / ".snakemake" / "incomplete" / "marker").read_text() == "partial"
    assert not (mirror / "gone.txt").exists()


def test_push_carries_an_app_owned_configfile_and_its_siblings(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    """A study submission's config lives under `.pypsa-app/`, which the push
    otherwise excludes: its directory travels, nothing else under the app
    dir does, and the mirror's own control files survive the `--delete`."""
    run_dir = workdir / ".pypsa-app" / "sessions" / "s1" / "runs" / "1"
    run_dir.mkdir(parents=True)
    (run_dir / "config.yaml").write_text("run: {}")
    (run_dir / "scenarios.yaml").write_text("a: {}")
    for rel, body in (
        ("rules/extra.smk", "rule a: pass"),
        ("scripts/helper.py", "x = 1"),
        ("data/input.csv", "a,b"),
    ):
        (run_dir / rel).parent.mkdir(exist_ok=True)
        (run_dir / rel).write_text(body)
    (workdir / ".pypsa-app" / "sessions" / "s1" / "figure.png").write_text("hub-only")
    (workdir / ".pypsa-app" / "project.json").write_text("hub-only")
    configfile = ".pypsa-app/sessions/s1/runs/1/config.yaml"
    backend = make_backend(sleep=0.1)

    backend.create(
        JOB_ID, JobCreate(workdir_path=str(workdir), configfile=configfile), []
    )
    _wait_for_exit(backend, JOB_ID, str(workdir))
    mirror = Path(backend.mirror(str(workdir)))
    backend.create(
        "job-2", JobCreate(workdir_path=str(workdir), configfile=configfile), []
    )
    _wait_for_exit(backend, "job-2", str(workdir))

    pushed = mirror / ".pypsa-app" / "sessions" / "s1"
    assert (pushed / "runs" / "1" / "config.yaml").read_text() == "run: {}"
    assert (pushed / "runs" / "1" / "scenarios.yaml").read_text() == "a: {}"
    assert (pushed / "runs" / "1" / "rules" / "extra.smk").read_text() == "rule a: pass"
    assert (pushed / "runs" / "1" / "scripts" / "helper.py").read_text() == "x = 1"
    assert (pushed / "runs" / "1" / "data" / "input.csv").read_text() == "a,b"
    assert not (pushed / "figure.png").exists()
    assert not (mirror / ".pypsa-app" / "project.json").exists()
    assert (mirror / ".pypsa-app" / "runs" / JOB_ID / "run.sh").exists()


def test_sync_excludes_pixi_and_pypsa_app_hub_content(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    (workdir / ".pixi").mkdir()
    (workdir / ".pixi" / "marker").write_text("hub-only")
    (workdir / ".pypsa-app").mkdir()
    (workdir / ".pypsa-app" / "unrelated.txt").write_text("hub-only")

    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    mirror = Path(backend.mirror(str(workdir)))
    assert not (mirror / ".pixi").exists()
    assert not (mirror / ".pypsa-app" / "unrelated.txt").exists()
    # The run's own control push (a separate, unfiltered rsync straight into
    # the mirror's control dir) still lands, proving the exclude is scoped to
    # the main worktree push and not blocking the run itself.
    assert (mirror / control.APP_DIR / control.RUNS_DIR / JOB_ID / "run.sh").exists()


def test_collect_pulls_a_mirror_only_file_keeping_its_mtime(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    mirror = Path(backend.mirror(str(workdir)))
    output = mirror / "results" / "output.txt"
    output.parent.mkdir(parents=True)
    output.write_text("mirror output")
    mtime = int(time.time()) - 1000
    os.utime(output, (mtime, mtime))

    result = backend.collect(JOB_ID, str(workdir), None)

    hub_output = workdir / "results" / "output.txt"
    assert hub_output.read_text() == "mirror output"
    assert int(hub_output.stat().st_mtime) == mtime
    assert result.skipped_paths == []


def test_collect_skips_a_path_newer_on_the_hub(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    """`--update` (hub wins) itself, real rsync semantics regardless of
    which rsync implementation is on `PATH` (this dev machine's own is not
    necessarily GNU rsync, whose exact skip wording the next test pins).
    When it is GNU rsync, also assert the live `-vv` output actually
    contains the "<path> is newer" line `_SKIPPED_PATH_RE` parses, so the
    canned-output test below is not the only thing pinning that wording
    against reality."""
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    mirror = Path(backend.mirror(str(workdir)))
    rel = "results/kept.txt"
    mirror_file = mirror / rel
    hub_file = workdir / rel
    mirror_file.parent.mkdir(parents=True)
    hub_file.parent.mkdir(parents=True)
    mirror_file.write_text("mirror version")
    hub_file.write_text("hub version")
    now = int(time.time())
    os.utime(mirror_file, (now - 1000, now - 1000))
    os.utime(hub_file, (now, now))

    result = backend.collect(JOB_ID, str(workdir), None)

    assert hub_file.read_text() == "hub version"
    if _rsync_is_gnu():
        assert result.skipped_paths == [rel]


def test_collect_parses_rsyncs_skipped_path_lines(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The parsing of GNU rsync's own `-vv` "<path> is newer" wording, the
    production target -- pinned against a canned result rather than a live
    rsync invocation, since this dev machine's rsync may not be GNU's and
    format the skip differently."""
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    canned = CommandResult(
        argv=("rsync",),
        returncode=0,
        stdout="deflate up to date\nresults/kept.txt is newer\n",
        stderr="",
    )
    monkeypatch.setattr(backend._session, "rsync", lambda *a, **kw: canned)

    result = backend.collect(JOB_ID, str(workdir), None)

    assert result.skipped_paths == ["results/kept.txt"]


PYPSA_EUR_ORIGIN = "https://github.com/PyPSA/pypsa-eur"


def _seed_mirror_inputs(mirror: Path) -> None:
    for rel in ("data/bundle/cutout.nc", "cutouts/europe.nc", "results/out.txt"):
        (mirror / rel).parent.mkdir(parents=True, exist_ok=True)
        (mirror / rel).write_text(rel)


def test_collect_never_pulls_a_catalog_workflows_retrieved_inputs(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    git("remote", "add", "origin", PYPSA_EUR_ORIGIN, cwd=workdir)
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))
    _seed_mirror_inputs(Path(backend.mirror(str(workdir))))

    backend.collect(JOB_ID, str(workdir), None)

    assert not (workdir / "data").exists()
    assert not (workdir / "cutouts").exists()
    assert (workdir / "results" / "out.txt").read_text() == "results/out.txt"


def test_collect_pull_patterns_cannot_reach_retrieved_inputs(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    git("remote", "add", "origin", PYPSA_EUR_ORIGIN, cwd=workdir)
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))
    _seed_mirror_inputs(Path(backend.mirror(str(workdir))))

    backend.collect(JOB_ID, str(workdir), ["data/**", "cutouts/**"])

    assert not (workdir / "data" / "bundle" / "cutout.nc").exists()
    assert not (workdir / "cutouts" / "europe.nc").exists()


@pytest.mark.parametrize("origin", [None, "https://github.com/someone/my-model"])
def test_collect_pulls_inputs_of_a_workdir_outside_the_catalog(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    origin: str | None,
) -> None:
    if origin is not None:
        git("remote", "add", "origin", origin, cwd=workdir)
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))
    _seed_mirror_inputs(Path(backend.mirror(str(workdir))))

    backend.collect(JOB_ID, str(workdir), None)

    assert (workdir / "data" / "bundle" / "cutout.nc").exists()
    assert (workdir / "cutouts" / "europe.nc").exists()


def test_symlink_listing_skips_retrieved_input_roots(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    git("remote", "add", "origin", PYPSA_EUR_ORIGIN, cwd=workdir)
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))
    mirror = backend.mirror(str(workdir))
    commands: list[str] = []
    real_run = backend._session.run

    def _recording_run(command: str, **kwargs: object) -> CommandResult:
        commands.append(command)
        return real_run(command, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(backend._session, "run", _recording_run)

    backend.collect(JOB_ID, str(workdir), None)

    find = next(c for c in commands if " -type l " in c)
    assert f"-not -path '{mirror}/data/*'" in find
    assert f"-not -path '{mirror}/cutouts/*'" in find


def _pypsa_eur_like(workdir: Path) -> None:
    """A hub checkout shaped like pypsa-eur: tracked inputs under `data/`,
    retrieved ones gitignored, origin resolving to the catalog entry."""
    (workdir / ".gitignore").write_text("/data/bundle/\n/data/*.nc\n/cutouts\n")
    (workdir / "data").mkdir()
    (workdir / "data" / "tracked.csv").write_text("tracked")
    git("add", "-A", cwd=workdir)
    git("commit", "-m", "inputs", cwd=workdir)
    git("remote", "add", "origin", PYPSA_EUR_ORIGIN, cwd=workdir)


def test_dispatch_never_re_poisons_the_mirrors_retrieved_inputs(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    """The z3 regression: a truncated retrieved file left on the hub must
    not overwrite the cluster's good copy on the next dispatch, and the
    round trip after it brings no retrieved input home."""
    _pypsa_eur_like(workdir)
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))
    mirror = Path(backend.mirror(str(workdir)))
    good = mirror / "data" / "bundle" / "cutout.nc"
    good.parent.mkdir(parents=True)
    good.write_text("good")
    (mirror / "cutouts").mkdir()
    (mirror / "cutouts" / "europe.nc").write_text("good")
    stale = workdir / "data" / "bundle" / "cutout.nc"
    stale.parent.mkdir(parents=True)
    stale.write_text("truncated")
    (workdir / "data" / "tracked.csv").write_text("edited")

    backend.create("job-2", JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, "job-2", str(workdir))

    assert good.read_text() == "good"
    assert (mirror / "cutouts" / "europe.nc").read_text() == "good"
    assert (mirror / "data" / "tracked.csv").read_text() == "edited"

    (mirror / "results").mkdir()
    (mirror / "results" / "out.txt").write_text("result")
    stale.unlink()
    backend.collect("job-2", str(workdir), None)

    assert (workdir / "results" / "out.txt").read_text() == "result"
    assert not stale.exists()
    assert not (workdir / "cutouts").exists()


def test_push_carries_tracked_and_unignored_inputs(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    _pypsa_eur_like(workdir)
    (workdir / "data" / "user.csv").write_text("user")
    (workdir / "data" / "retrieved.nc").write_text("retrieved")

    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    mirror = Path(backend.mirror(str(workdir)))
    assert (mirror / "data" / "tracked.csv").read_text() == "tracked"
    assert (mirror / "data" / "user.csv").read_text() == "user"
    assert not (mirror / "data" / "retrieved.nc").exists()


def test_push_delete_spares_a_retrieved_root_the_hub_lacks(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    _pypsa_eur_like(workdir)
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))
    mirror = Path(backend.mirror(str(workdir)))
    (mirror / "cutouts").mkdir()
    (mirror / "cutouts" / "europe.nc").write_text("cluster-only")

    backend.create("job-2", JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, "job-2", str(workdir))

    assert not (workdir / "cutouts").exists()
    assert (mirror / "cutouts" / "europe.nc").read_text() == "cluster-only"


@pytest.mark.parametrize(
    ("ignored", "tracked"),
    [("star*.nc", "starX.nc"), ("b[1].nc", "b1.nc"), ("what?.nc", "whatX.nc")],
)
def test_push_excludes_an_ignored_input_by_its_literal_name(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    ignored: str,
    tracked: str,
) -> None:
    """Unescaped, `star*.nc` would also exclude the tracked `starX.nc` and
    `b[1].nc` would match `b1.nc` instead of itself."""
    _pypsa_eur_like(workdir)
    (workdir / "data" / tracked).write_text("tracked")
    git("add", "-f", f"data/{tracked}", cwd=workdir)
    git("commit", "-m", "force-tracked input", cwd=workdir)
    (workdir / "data" / ignored).write_text("retrieved")

    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    mirror = Path(backend.mirror(str(workdir)))
    assert not (mirror / "data" / ignored).exists()
    assert (mirror / "data" / tracked).read_text() == "tracked"


def test_push_refuses_when_git_cannot_list_ignored_inputs(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _pypsa_eur_like(workdir)
    real_run_git = slurm_ssh.run_git

    def _failing_ls_files(args: list[str], **kwargs: object) -> CommandResult:
        if args[0] == "ls-files":
            return CommandResult(argv=("git",), returncode=128, stdout="", stderr="")
        return real_run_git(args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(slurm_ssh, "run_git", _failing_ls_files)
    backend = make_backend(sleep=0.1)

    with pytest.raises(ComputeError) as excinfo:
        backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])

    assert excinfo.value.status_code == 500
    mirror = Path(backend.mirror(str(workdir)))
    assert not (mirror / "Snakefile").exists()
    assert not (mirror / control.APP_DIR / control.RUNS_DIR / JOB_ID).exists()


def test_push_carries_ignored_inputs_of_a_workdir_outside_the_catalog(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    (workdir / ".gitignore").write_text("/data/*.nc\n")
    git("add", "-A", cwd=workdir)
    git("commit", "-m", "ignore", cwd=workdir)
    (workdir / "data").mkdir()
    (workdir / "data" / "retrieved.nc").write_text("retrieved")

    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    mirror = Path(backend.mirror(str(workdir)))
    assert (mirror / "data" / "retrieved.nc").read_text() == "retrieved"


def test_push_carries_git_but_collect_never_pulls_it_back(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    mirror = Path(backend.mirror(str(workdir)))
    assert (mirror / ".git" / "HEAD").exists()
    hub_config = (workdir / ".git" / "config").read_text()
    future = int(time.time()) + 1000
    (mirror / ".git" / "config").write_text("[core]\n\tfsmonitor = planted\n")
    os.utime(mirror / ".git" / "config", (future, future))
    (mirror / ".git" / "planted").write_text("planted")
    output = mirror / "results" / "output.txt"
    output.parent.mkdir(parents=True)
    output.write_text("mirror output")

    backend.collect(JOB_ID, str(workdir), None)

    assert (workdir / ".git" / "config").read_text() == hub_config
    assert not (workdir / ".git" / "planted").exists()
    assert (workdir / "results" / "output.txt").read_text() == "mirror output"


def test_collect_with_pull_patterns_restricts_what_arrives(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    mirror = Path(backend.mirror(str(workdir)))
    (mirror / "results").mkdir()
    (mirror / "results" / "output.txt").write_text("kept")
    (mirror / "logs").mkdir()
    (mirror / "logs" / "run.log").write_text("dropped")

    backend.collect(JOB_ID, str(workdir), ["results/**"])

    assert (workdir / "results" / "output.txt").read_text() == "kept"
    assert not (workdir / "logs" / "run.log").exists()
    # --prune-empty-dirs: the pattern's own --include=*/ would otherwise
    # recreate every mirror directory as an empty skeleton before the
    # file-level include/exclude filters anything out.
    assert not (workdir / "logs").exists()


def test_collect_dereferences_a_mirror_symlink_with_its_own_mtime(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    mirror = Path(backend.mirror(str(workdir)))
    cache_target = mirror / "cache_store" / "blob"
    cache_target.parent.mkdir(parents=True)
    cache_target.write_text("cached content")
    now = int(time.time())
    os.utime(cache_target, (now, now))

    link = mirror / "results" / "cached.nc"
    link.parent.mkdir(parents=True)
    link.symlink_to(cache_target)
    link_mtime = now - 5000
    os.utime(link, (link_mtime, link_mtime), follow_symlinks=False)

    backend.collect(JOB_ID, str(workdir), None)

    hub_file = workdir / "results" / "cached.nc"
    assert hub_file.is_file()
    assert not hub_file.is_symlink()
    assert hub_file.read_text() == "cached content"
    assert int(hub_file.stat().st_mtime) == link_mtime


def test_collect_leaves_a_hub_only_file_untouched(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    hub_only = workdir / "notes.txt"
    hub_only.write_text("hub only")

    backend.collect(JOB_ID, str(workdir), None)

    assert hub_only.read_text() == "hub only"


def test_collect_is_a_noop_when_the_run_never_reached_the_mirror(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    """No `create` ever ran for this job id, so its `rctl/run.sh` marker
    never landed. `collect` must recognize that and return empty rather than
    rsyncing a workdir with nothing (or a sibling's mirror) behind it."""
    backend = make_backend(sleep=0.1)

    result = backend.collect("never-created", str(workdir), None)

    assert result.skipped_paths == []


def test_collect_is_a_noop_after_a_409_sibling_refusal(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    """A `create` refused by `_check_no_live_siblings` never pushes this
    job's own control marker. `collect` on that job id must not fall back to
    pulling the workdir's mirror, which belongs to the still-running
    sibling, mid-write."""
    backend = make_backend(sleep=30.0)
    backend.create("sibling-a", JobCreate(workdir_path=str(workdir)), [])

    with pytest.raises(ComputeError) as exc_info:
        backend.create("job-2", JobCreate(workdir_path=str(workdir)), [])
    assert exc_info.value.status_code == 409

    (Path(backend.mirror(str(workdir))) / "partial.txt").write_text("sibling mid-write")

    result = backend.collect("job-2", str(workdir), None)

    assert result.skipped_paths == []
    assert not (workdir / "partial.txt").exists()
    backend.cancel("sibling-a", str(workdir))


def test_collect_raises_on_an_ssh_transport_failure_leaving_the_hub_unchanged(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    marker = workdir / "notes.txt"
    marker.write_text("before")

    failing_dir = tmp_path / "failing-ssh"
    failing_dir.mkdir()
    failing_ssh = failing_dir / "ssh"
    failing_ssh.write_text(
        "#!/bin/bash\necho 'Host key verification failed.' >&2\nexit 255\n"
    )
    failing_ssh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{failing_dir}:{os.environ['PATH']}")

    with pytest.raises(ComputeError) as exc_info:
        backend.collect(JOB_ID, str(workdir), None)
    assert exc_info.value.status_code == 503

    assert marker.read_text() == "before"


def _run_sh(backend: SlurmSshComputeBackend, workdir: Path) -> str:
    rctl = Path(control.control_dir(backend.mirror(str(workdir)), JOB_ID))
    return (rctl / control.RUN_SCRIPT).read_text()


def test_create_without_a_profile_refuses_422_and_pushes_nothing(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "empty-xdg"))
    backend = make_backend()
    probe = backend._session.run(
        "test -f /etc/xdg/snakemake/slurm/config.yaml", check=False
    )
    if probe.ok:
        pytest.skip("host carries /etc/xdg/snakemake/slurm")

    with pytest.raises(ComputeError) as exc:
        backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])

    assert exc.value.status_code == 422
    assert exc.value.detail == REASON_PROFILE_MISSING.format(
        name="slurm", host="cluster"
    )
    assert exc.value.detail.startswith("Snakemake profile 'slurm' not found")
    assert "executor: slurm" in exc.value.detail
    assert not Path(backend.mirror(str(workdir))).exists()


def test_profile_resources_reach_the_env_install_srun(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    tmp_path: Path,
) -> None:
    write_slurm_profile(tmp_path / "xdg", partition="p1", account="a1")
    backend = make_backend()

    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    srun_line = next(
        line for line in _run_sh(backend, workdir).splitlines() if "srun" in line
    )
    for arg in ("--partition=p1", "--account=a1", "--time=60"):
        assert arg in srun_line


def _system_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, partition: str
) -> None:
    root = tmp_path / "etc-xdg"
    write_slurm_profile(root, partition=partition)
    monkeypatch.setattr(slurm_ssh, "SYSTEM_PROFILE_ROOT", f"{root}/snakemake")


def test_user_profile_wins_over_the_system_one(
    make_backend: Callable[..., SlurmSshComputeBackend],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    write_slurm_profile(tmp_path / "xdg", partition="user-part")
    _system_root(monkeypatch, tmp_path, "system-part")

    resources = make_backend().resolve_profile()

    assert resources.partition == "user-part"


def test_system_profile_is_used_when_the_user_one_is_absent(
    make_backend: Callable[..., SlurmSshComputeBackend],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "empty-xdg"))
    _system_root(monkeypatch, tmp_path, "system-part")

    resources = make_backend().resolve_profile()

    assert resources.partition == "system-part"


def test_v8_profile_file_is_read(
    make_backend: Callable[..., SlurmSshComputeBackend], tmp_path: Path
) -> None:
    write_slurm_profile(
        tmp_path / "xdg", partition="v8-part", filename="config.v8+.yaml"
    )

    assert make_backend().resolve_profile().partition == "v8-part"


def test_v8_profile_file_wins_over_config_yaml(
    make_backend: Callable[..., SlurmSshComputeBackend], tmp_path: Path
) -> None:
    write_slurm_profile(tmp_path / "xdg", partition="old-part")
    write_slurm_profile(
        tmp_path / "xdg", partition="v8-part", filename="config.v8+.yaml"
    )

    assert make_backend().resolve_profile().partition == "v8-part"


def test_malformed_profile_refuses_422_naming_the_profile(
    make_backend: Callable[..., SlurmSshComputeBackend], tmp_path: Path
) -> None:
    path = write_slurm_profile(tmp_path / "xdg")
    path.write_text("a: [\n")

    with pytest.raises(ComputeError) as exc:
        make_backend().resolve_profile()

    assert exc.value.status_code == 422
    assert exc.value.detail == REASON_PROFILE_INVALID.format(
        name="slurm", host="cluster"
    )


def test_run_sh_uses_the_profile_and_the_derived_pixi(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    tmp_path: Path,
) -> None:
    backend = make_backend()

    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))

    script = _run_sh(backend, workdir)
    assert "--profile slurm" in script
    assert "--default-resources" not in script
    assert backend.pixi_path == pixi_binary_path(str(tmp_path / "remote"))
    assert backend.pixi_path in script


def test_run_sh_merges_sticky_args_per_key(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
) -> None:
    backend = make_backend()
    backend._spec = backend._spec.model_copy(
        update={"snakemake_args": ["--set-resources", "a:mem_mb=1", "b:mem_mb=1"]}
    )

    backend.create(
        JOB_ID,
        JobCreate(
            workdir_path=str(workdir),
            snakemake_args=["--set-resources", "b:mem_mb=9"],
        ),
        [],
    )
    _wait_for_exit(backend, JOB_ID, str(workdir))

    script = _run_sh(backend, workdir)
    assert "--profile slurm --set-resources a:mem_mb=1 b:mem_mb=9" in script
    assert script.count("--set-resources") == 1


def test_denied_snakemake_arg_fails_before_any_push(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
) -> None:
    backend = make_backend()

    with pytest.raises(ComputeError) as excinfo:
        backend.create(
            JOB_ID,
            JobCreate(workdir_path=str(workdir), snakemake_args=["--unlock"]),
            [],
        )

    assert excinfo.value.status_code == 422
    assert not Path(backend.mirror(str(workdir))).exists()
    assert not Path(control.control_dir(str(workdir), JOB_ID)).exists()


def test_status_carries_the_reason_file(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    backend = make_backend(exit_code=1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)), [])
    _wait_for_exit(backend, JOB_ID, str(workdir))
    assert backend.status(JOB_ID, str(workdir)).reason is None

    rctl = Path(control.control_dir(backend.mirror(str(workdir)), JOB_ID))
    (rctl / control.REASON_FILE).write_text("because\n")

    assert backend.status(JOB_ID, str(workdir)).reason == "because"


def test_read_workdir_tail_reads_the_mirror_path(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = make_backend()
    mirror = backend.mirror(str(workdir))
    seen: list[str] = []
    original_run = backend._session.run

    def _spy(command: str, **kwargs: object) -> CommandResult:
        seen.append(command)
        return original_run(command, **kwargs)

    monkeypatch.setattr(backend._session, "run", _spy)

    assert backend.read_workdir_tail(str(workdir), "logs/x.log", 10) is None
    assert any(f"{mirror}/logs/x.log" in command for command in seen)
    assert not any(str(workdir) in command for command in seen)


def test_read_workdir_tail_raises_on_an_ssh_transport_failure(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = make_backend()

    def _down(command: str, **kwargs: object) -> CommandResult:
        return CommandResult(
            argv=("ssh",), returncode=255, stdout="", stderr="Host unreachable"
        )

    monkeypatch.setattr(backend._session, "run", _down)

    with pytest.raises(ComputeError) as exc_info:
        backend.read_workdir_tail(str(workdir), "a.log", 10)
    assert exc_info.value.status_code == 503


def test_find_job_logs_runs_one_find_over_the_mirror_and_relativizes(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = make_backend()
    mirror = backend.mirror(str(workdir))
    seen: list[str] = []

    def _found(command: str, **kwargs: object) -> CommandResult:
        seen.append(command)
        return CommandResult(
            argv=("ssh",),
            returncode=1,  # one of the two directories is missing
            stdout=(
                f"{mirror}/logs/slurm/smk-gas-run=a-5346061.out\n"
                f"{mirror}/logs/slurm/smk-gas-run=b-15346061.out\n"
                f"{mirror}/.snakemake/slurm_logs/rule_x/5346061.log\n"
            ),
            stderr="",
        )

    monkeypatch.setattr(backend._session, "run", _found)

    assert backend.find_job_logs(str(workdir), "5346061") == [
        ".snakemake/slurm_logs/rule_x/5346061.log",
        "logs/slurm/smk-gas-run=a-5346061.out",
    ]
    (command,) = seen
    assert command.startswith("find ")
    assert f"{mirror}/logs/slurm" in command
    assert f"{mirror}/.snakemake/slurm_logs" in command
    assert "'*5346061*'" in command
    assert str(workdir) not in command


def test_find_job_logs_rejects_a_malformed_id_without_ssh(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = make_backend()

    def _never(command: str, **kwargs: object) -> CommandResult:
        raise AssertionError(command)

    monkeypatch.setattr(backend._session, "run", _never)

    assert backend.find_job_logs(str(workdir), "5346061; rm -rf /") == []


def test_find_job_logs_raises_on_an_ssh_transport_failure(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = make_backend()

    def _down(command: str, **kwargs: object) -> CommandResult:
        return CommandResult(
            argv=("ssh",), returncode=255, stdout="", stderr="Host unreachable"
        )

    monkeypatch.setattr(backend._session, "run", _down)

    with pytest.raises(ComputeError) as exc_info:
        backend.find_job_logs(str(workdir), "5346061")
    assert exc_info.value.status_code == 503


def test_workdir_relative_maps_a_symlink_resolved_mirror_prefix(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    backend = make_backend()
    basename = Path(backend.mirror(str(workdir))).name

    assert (
        backend.workdir_relative(
            str(workdir), f"/beegfs/scratch/u/{basename}/logs/x.log"
        )
        == "logs/x.log"
    )


def test_workdir_relative_ignores_a_lookalike_directory_name(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    backend = make_backend()
    lookalike = f"{workdir.name}-1a2b3c4d"

    assert backend.mirror(str(workdir)).rsplit("/", 1)[1] != lookalike
    assert backend.workdir_relative(str(workdir), f"/x/{lookalike}/logs/x.log") is None
