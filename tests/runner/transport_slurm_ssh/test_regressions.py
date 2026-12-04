"""`SlurmSshTransport` review follow-ups, over the fake `ssh`/`rsync`/Slurm shims."""

from __future__ import annotations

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
from runner.models import JobCreate
from runner.transports.slurm_ssh import (
    MirrorRules,
    SlurmSshTransport,
)
from tests.runner.transport_slurm_ssh.helpers import JOB_ID, EnvRig, _rctl

if TYPE_CHECKING:
    from collections.abc import Callable

    from runner.transports.slurm_envs import RemoteEnvStore

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)


# --- review follow-ups ------------------------------------------------------


async def test_tilde_pixi_cache_dir_resolves_against_the_login_nodes_home(
    make_envs: Callable[..., RemoteEnvStore],
    rig: EnvRig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig.place_pixi()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(tmp_path)

    await make_envs(pixi_cache_dir="~/pixi-cache").ensure_env(str(rig.workdir))

    (call,) = rig.sruns
    assert f"PIXI_CACHE_DIR={home}/pixi-cache" in call
    assert (home / "pixi-cache").is_dir()
    assert not (tmp_path / "~").exists()


async def test_ensure_env_ready_check_ignores_a_pypsa_app_segment_in_the_root(
    make_envs: Callable[..., RemoteEnvStore],
    rig: EnvRig,
    tmp_path: Path,
) -> None:
    root = tmp_path / "a" / control.APP_DIR / "remote"
    root.mkdir(parents=True)
    rig.remote_root = root
    rig.place_pixi()
    envs = make_envs(remote_root=str(root))

    first = await envs.ensure_env(str(rig.workdir))
    second = await envs.ensure_env(str(rig.workdir))

    assert first == second
    assert len(rig.sruns) == 1


async def test_is_alive_an_empty_pid_file_falls_back_to_the_launch_window(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport(launch_timeout=10.0)
    await transport.write_file(
        str(control.control_file(str(workdir), JOB_ID, "run.sh")), "true\n"
    )
    await transport.write_file(
        str(control.control_file(str(workdir), JOB_ID, control.PID_FILE)), ""
    )

    assert await transport.is_alive(JOB_ID, str(workdir)) is True


@pytest.mark.parametrize("variant", ["/hub/p/", "/hub//p", "/hub/./p"])
async def test_mirror_normalizes_the_workdir_first(
    make_transport: Callable[..., SlurmSshTransport], variant: str
) -> None:
    transport = make_transport()

    assert await transport.mirror(variant) == await transport.mirror("/hub/p")


async def test_collect_restores_only_mtimes_of_files_the_pull_wrote(
    pulled: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, mirror = pulled
    referent = mirror / "store" / "blob"
    referent.parent.mkdir()
    referent.write_text("same")
    now = int(time.time()) - 100
    os.utime(referent, (now, now))
    link = mirror / "cached.nc"
    link.symlink_to(referent)
    os.utime(link, (now - 5000, now - 5000), follow_symlinks=False)
    # Already up to date on the hub, so the pull writes nothing there.
    (workdir / "cached.nc").write_text("same")
    os.utime(workdir / "cached.nc", (now, now))

    await transport.collect(JOB_ID, str(workdir), None)

    assert int((workdir / "cached.nc").stat().st_mtime) == now


async def test_collect_survives_a_failing_symlink_listing(
    pulled: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, mirror = pulled
    (mirror / "out.txt").write_text("mirror output")
    real_run = transport._session.run

    async def _failing_find(command: str, **kwargs: object):
        if " -type l " in command:
            command = f"{command}; exit 1"
        return await real_run(command, **kwargs)  # type: ignore[arg-type]

    transport._session.run = _failing_find  # type: ignore[method-assign]

    await transport.collect(JOB_ID, str(workdir), None)

    assert (workdir / "out.txt").read_text() == "mirror output"


async def test_collect_needs_only_the_retrieved_roots_not_the_ignored_listing(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    def _broken_rules(_wd: str) -> MirrorRules:
        msg = "git ls-files failed"
        raise RuntimeError(msg)

    transport = make_transport(rules=_broken_rules, roots=lambda _wd: ("/data",))
    mirror = Path(await transport.mirror(str(workdir)))
    _rctl(str(mirror)).mkdir(parents=True)
    (_rctl(str(mirror)) / control.RUN_SCRIPT).write_text("#!/bin/bash\n")
    (mirror / "out.txt").write_text("mirror output")
    (mirror / "data").mkdir()
    (mirror / "data" / "cutout.nc").write_text("cluster")

    await transport.collect(JOB_ID, str(workdir), None)

    assert (workdir / "out.txt").read_text() == "mirror output"
    assert not (workdir / "data").exists()


@pytest.mark.parametrize(
    "path",
    [
        "/hub/project/../../etc/passwd",
        "/hub/project/x.pypsa-app/runs",
        "~2/file",
    ],
)
async def test_target_path_refuses_escapes_and_lookalikes(
    make_transport: Callable[..., SlurmSshTransport],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    transport = make_transport(remote_root="~/remote")

    with pytest.raises(TransportError, match="path outside the remote root"):
        await transport.target_path(path)


async def test_target_path_refuses_a_sibling_sharing_the_roots_prefix(
    make_transport: Callable[..., SlurmSshTransport], remote_root: Path
) -> None:
    transport = make_transport()

    with pytest.raises(TransportError, match="path outside the remote root"):
        await transport.target_path(f"{remote_root}2/file")


@pytest.mark.parametrize(
    ("root", "expected"),
    [("/data", "/data/***"), ("/data/", "/data/***")],
)
async def test_stage_protects_keep_and_retrieved_roots_in_the_rsync_argv(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    root: str,
    expected: str,
) -> None:
    transport = make_transport(rules=lambda _wd: MirrorRules(retrieved_roots=(root,)))
    argvs: list[list[str]] = []

    async def _record(args: list[str], **_kwargs: object):
        argvs.append(list(args))
        return

    transport._session.rsync = _record  # type: ignore[method-assign]
    spec = JobCreate(workdir_path=str(workdir), keep=["/kept/"])

    await transport.stage(JOB_ID, str(workdir), spec)

    (argv,) = argvs
    assert "--filter=P /kept/***" in argv
    assert f"--filter=P {expected}" in argv
