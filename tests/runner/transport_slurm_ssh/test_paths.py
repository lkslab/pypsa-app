"""`SlurmSshTransport` path mapping, file verbs, age and liveness, over the fake `ssh`/`rsync`/Slurm shims."""

from __future__ import annotations

import hashlib
import os
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from runner import control
from runner.errors import (
    TransportError,
)
from runner.transports.slurm_envs import RemoteEnvStore
from tests.runner.transport_slurm_ssh.helpers import JOB_ID, _rctl

if TYPE_CHECKING:
    import subprocess
    from collections.abc import Callable

    from runner.transports.slurm_ssh import (
        SlurmSshTransport,
    )

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)


# --- path mapping -----------------------------------------------------------


async def test_mirror_is_basename_plus_digest_stable_across_instances(
    make_transport: Callable[..., SlurmSshTransport], remote_root: Path
) -> None:
    first, second = make_transport(), make_transport()

    mirror = await first.mirror("/hub/a/project")

    digest = hashlib.sha256(b"/hub/a/project").hexdigest()[:8]
    assert mirror == f"{remote_root}/project-{digest}"
    assert await second.mirror("/hub/a/project") == mirror
    assert await first.mirror("/hub/b/project") != mirror


async def test_tilde_root_resolves_home_once(
    make_transport: Callable[..., SlurmSshTransport],
    shim_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    transport = make_transport(remote_root="~/remote")

    pixi = await RemoteEnvStore(transport).pixi_path()
    mirror = await transport.mirror("/hub/project")

    assert pixi == f"{tmp_path}/home/remote/.pixi/bin/pixi"
    assert mirror.startswith(f"{tmp_path}/home/remote/project-")
    calls = (shim_dir / "calls.log").read_text()
    assert calls.count('printf %s "$HOME"') == 1


async def test_unresolvable_home_is_a_transport_error_naming_the_host(
    make_transport: Callable[..., SlurmSshTransport], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", "")
    transport = make_transport(remote_root="~/remote")

    with pytest.raises(TransportError, match="cluster"):
        await transport.remote_root()


async def test_hub_control_path_maps_under_the_mirror(
    make_transport: Callable[..., SlurmSshTransport], remote_root: Path
) -> None:
    transport = make_transport()
    mirror = await transport.mirror("/hub/project")

    mapped = await transport.target_path(
        str(control.control_dir("/hub/project", JOB_ID))
    )

    assert mapped == f"{mirror}/.pypsa-app/runs/{JOB_ID}"
    assert await transport.target_path(str(remote_root / ".pixi/bin/pixi")) == str(
        remote_root / ".pixi/bin/pixi"
    )


async def test_tilde_cache_path_maps_under_the_root(
    make_transport: Callable[..., SlurmSshTransport],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    transport = make_transport(remote_root="~/remote")

    assert await transport.target_path("~/remote/.cache") == f"{tmp_path}/remote/.cache"


@pytest.mark.parametrize(
    "path", ["/elsewhere/file", "/hub/project", "relative/path", "~/other/place"]
)
async def test_path_outside_the_root_raises(
    make_transport: Callable[..., SlurmSshTransport],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    transport = make_transport(remote_root="~/remote")

    with pytest.raises(TransportError, match="path outside the remote root"):
        await transport.target_path(path)


# --- file verbs, age, liveness ---------------------------------------------


async def test_file_verbs_round_trip_through_the_mirror(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()
    mirror = Path(await transport.mirror(str(workdir)))
    script = str(control.control_file(str(workdir), JOB_ID, "run.sh"))

    await transport.write_file(script, "echo hi\n", executable=True)

    on_disk = _rctl(str(mirror)) / "run.sh"
    assert on_disk.read_text() == "echo hi\n"
    assert os.access(on_disk, os.X_OK)
    assert await transport.file_size(script) == len("echo hi\n")
    assert await transport.read_range(script, 5, 2) == b"hi"
    runs = str(Path(workdir) / ".pypsa-app" / "runs")
    assert await transport.list_dir(runs) == [JOB_ID]
    assert await transport.list_dir(f"{runs}/missing") == []

    await transport.remove_tree(str(control.control_dir(str(workdir), JOB_ID)))

    assert not _rctl(str(mirror)).exists()


async def test_run_with_cwd_executes_in_the_mirror(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()
    mirror = await transport.mirror(str(workdir))
    Path(mirror).mkdir(parents=True)

    result = await transport.run("pwd -P", cwd=str(workdir))

    assert result.exit_status == 0
    assert Path(result.stdout.strip()).resolve() == Path(mirror).resolve()


async def test_age_of_a_fresh_and_a_missing_file(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()
    heartbeat = str(control.control_file(str(workdir), JOB_ID, "heartbeat"))
    await transport.write_file(heartbeat, "")

    fresh = await transport.age(heartbeat)

    assert fresh is not None
    assert 0 <= fresh < 5
    assert await transport.age(heartbeat + "-missing") is None


async def test_is_alive_follows_the_pid_files_process_group(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    live_group: subprocess.Popen[bytes],
) -> None:
    transport = make_transport()
    pid_file = str(control.control_file(str(workdir), JOB_ID, "pid"))
    await transport.write_file(pid_file, str(live_group.pid))
    assert await transport.is_alive(JOB_ID, str(workdir)) is True

    live_group.kill()
    live_group.wait()

    assert await transport.is_alive(JOB_ID, str(workdir)) is False


async def test_is_alive_without_a_pid_depends_on_the_run_scripts_age(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport(launch_timeout=10.0)
    script = str(control.control_file(str(workdir), JOB_ID, "run.sh"))
    assert await transport.is_alive(JOB_ID, str(workdir)) is False
    await transport.write_file(script, "true\n")
    assert await transport.is_alive(JOB_ID, str(workdir)) is True

    mirror = await transport.mirror(str(workdir))
    old = time.time() - 120
    os.utime(_rctl(mirror) / "run.sh", (old, old))

    assert await transport.is_alive(JOB_ID, str(workdir)) is False
