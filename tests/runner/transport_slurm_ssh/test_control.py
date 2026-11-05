"""`SlurmSshTransport` terminate, probe, stage and the profile, over the fake `ssh`/`rsync`/Slurm shims."""

from __future__ import annotations

import getpass
import os
import shutil
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from runner import control
from runner.models import JobCreate
from runner.transports.slurm_ssh import (
    REASON_PROFILE_INVALID,
    REASON_PROFILE_MISSING,
    MirrorRules,
    ProfileError,
    ProfileResources,
    SlurmSshTransport,
    parse_profile_resources,
)
from runner.transports.ssh import SshTarget
from tests.runner.transport_slurm_ssh.helpers import JOB_ID, _rctl, needs_gnu_rsync
from tests.support.slurm_shim import write_slurm_profile

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)


# --- terminate --------------------------------------------------------------


async def test_terminate_scancels_the_mirrors_jobs_and_signals_the_group(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
    live_group: subprocess.Popen[bytes],
) -> None:
    transport = make_transport()
    mirror = await transport.mirror(str(workdir))
    await transport.write_file(
        str(control.control_file(str(workdir), JOB_ID, "pid")), str(live_group.pid)
    )
    (shim_dir / "squeue.txt").write_text(f"12345 {mirror}\n67890 /some/other/dir\n")

    assert await transport.terminate(JOB_ID, str(workdir)) is True

    calls = (shim_dir / "calls.log").read_text()
    assert "scancel 12345" in calls
    assert "67890" not in calls
    assert "squeue --user=u " in calls
    assert live_group.wait(timeout=5) != 0
    # A termination writes no marker, ShellBackend owns that.
    assert not (_rctl(mirror) / "cancelled").exists()


@pytest.fixture
def term_proof_group() -> subprocess.Popen[bytes]:
    proc = subprocess.Popen(
        ["bash", "-c", "trap '' TERM; sleep 30 & echo trapped; wait"],
        start_new_session=True,
        stdout=subprocess.PIPE,
    )
    assert proc.stdout is not None
    assert proc.stdout.readline() == b"trapped\n"
    yield proc
    proc.kill()
    proc.wait()
    proc.stdout.close()


async def test_terminate_force_kills_a_term_ignoring_group(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    term_proof_group: subprocess.Popen[bytes],
) -> None:
    proc = term_proof_group
    transport = make_transport()
    await transport.write_file(
        str(control.control_file(str(workdir), JOB_ID, "pid")), str(proc.pid)
    )

    assert await transport.terminate(JOB_ID, str(workdir), force=True) is True

    assert proc.wait(timeout=5) == -9


async def test_terminate_without_a_user_asks_for_the_login_nodes_user(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path, shim_dir: Path
) -> None:
    transport = make_transport(target=SshTarget(name="c", host="c"))

    assert await transport.terminate(JOB_ID, str(workdir)) is False

    user = os.environ.get("USER") or getpass.getuser()
    assert f"squeue --user={user} " in (shim_dir / "calls.log").read_text()


async def test_terminate_matches_a_symlinked_roots_resolved_path(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    shim_dir: Path,
    tmp_path: Path,
) -> None:
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    transport = make_transport(remote_root=str(link))
    mirror = await transport.mirror(str(workdir))
    Path(mirror).mkdir()
    (shim_dir / "squeue.txt").write_text(f"12345 {os.path.realpath(mirror)}\n")

    await transport.terminate(JOB_ID, str(workdir))

    assert "scancel 12345" in (shim_dir / "calls.log").read_text()


async def test_terminate_without_a_pid_file_signals_nothing(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    assert await make_transport().terminate(JOB_ID, str(workdir)) is False


# --- probe ------------------------------------------------------------------


async def test_probe_is_none_over_the_shim(
    make_transport: Callable[..., SlurmSshTransport],
) -> None:
    assert await make_transport().probe() is None


async def test_probe_carries_sinfos_stderr(
    make_transport: Callable[..., SlurmSshTransport], shim_dir: Path
) -> None:
    sinfo = shim_dir / "sinfo"
    sinfo.write_text("#!/bin/bash\necho 'slurmctld unreachable' >&2\nexit 1\n")

    assert await make_transport().probe() == "slurmctld unreachable"


async def test_probe_carries_the_ssh_error(
    make_transport: Callable[..., SlurmSshTransport], shim_dir: Path
) -> None:
    ssh = shim_dir / "ssh"
    ssh.write_text("#!/bin/bash\necho 'connection refused' >&2\nexit 255\n")

    assert await make_transport().probe() == "connection refused"


async def test_probe_carries_the_timeout_text(
    make_transport: Callable[..., SlurmSshTransport],
    shim_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (shim_dir / "ssh").write_text("#!/bin/bash\nsleep 5\n")
    monkeypatch.setattr("runner.transports.slurm_ssh.PROBE_TIMEOUT", 0.2)

    detail = await make_transport().probe()

    assert detail is not None
    assert "timed out" in detail


# --- stage ------------------------------------------------------------------


async def test_stage_creates_the_control_dir_and_pushes_git(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()
    mirror = await transport.mirror(str(workdir))

    await transport.stage(JOB_ID, str(workdir), JobCreate(workdir_path=str(workdir)))

    assert _rctl(mirror).is_dir()
    assert (Path(mirror) / ".git" / "HEAD").exists()
    assert (Path(mirror) / "Snakefile").exists()


async def test_stage_propagates_hub_deletions_and_excludes_control_state(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport(sync_excludes=["*.record/"])
    mirror = Path(await transport.mirror(str(workdir)))
    spec = JobCreate(workdir_path=str(workdir))
    (workdir / "gone.txt").write_text("hub")
    (workdir / "x.record").mkdir()
    (workdir / "x.record" / "f").write_text("hub")
    (workdir / ".pixi").mkdir()
    (workdir / ".pixi" / "marker").write_text("hub")
    await transport.stage(JOB_ID, str(workdir), spec)
    assert (mirror / "gone.txt").exists()
    (workdir / "gone.txt").unlink()

    await transport.stage(JOB_ID, str(workdir), spec)

    assert not (mirror / "gone.txt").exists()
    assert not (mirror / "x.record").exists()
    assert not (mirror / ".pixi").exists()


@needs_gnu_rsync
async def test_stage_keeps_mirror_content_under_keep_and_retrieved_roots(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport(
        rules=lambda _wd: MirrorRules(retrieved_roots=("/cutouts",))
    )
    mirror = Path(await transport.mirror(str(workdir)))
    spec = JobCreate(workdir_path=str(workdir), keep=["/data/"])
    await transport.stage(JOB_ID, str(workdir), spec)
    (mirror / "data").mkdir()
    (mirror / "data" / "download.csv").write_text("cluster-only")
    (mirror / "cutouts").mkdir()
    (mirror / "cutouts" / "europe.nc").write_text("cluster-only")
    (mirror / "stale.txt").write_text("stale")

    await transport.stage(JOB_ID, str(workdir), spec)

    assert (mirror / "data" / "download.csv").read_text() == "cluster-only"
    assert (mirror / "cutouts" / "europe.nc").read_text() == "cluster-only"
    assert not (mirror / "stale.txt").exists()


@pytest.mark.parametrize(
    ("ignored", "tracked", "pattern"),
    [
        ("star*.nc", "starX.nc", r"star\*.nc"),
        ("b[1].nc", "b1.nc", r"b\[1].nc"),
        ("what?.nc", "whatX.nc", r"what\?.nc"),
    ],
    ids=["star", "bracket", "question"],
)
async def test_stage_excludes_an_ignored_path_by_its_literal_name(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    ignored: str,
    tracked: str,
    pattern: str,
) -> None:
    (workdir / "data").mkdir()
    (workdir / "data" / tracked).write_text("tracked")
    (workdir / "data" / ignored).write_text("retrieved")
    transport = make_transport(
        rules=lambda _wd: MirrorRules(ignored_paths=(f"/data/{pattern}",))
    )
    mirror = Path(await transport.mirror(str(workdir)))

    await transport.stage(JOB_ID, str(workdir), JobCreate(workdir_path=str(workdir)))

    assert not (mirror / "data" / ignored).exists()
    assert (mirror / "data" / tracked).read_text() == "tracked"


# --- profile ----------------------------------------------------------------


async def test_resolve_profile_prefers_the_user_profile_and_v8_file(
    make_transport: Callable[..., SlurmSshTransport], tmp_path: Path
) -> None:
    xdg = tmp_path / "xdg"
    write_slurm_profile(xdg, partition="plain")
    write_slurm_profile(xdg, partition="v8", account="acct", filename="config.v8+.yaml")

    resolved = await make_transport().resolve_profile()

    assert resolved == ProfileResources(partition="v8", account="acct")


async def test_resolve_profile_falls_back_to_the_system_root(
    make_transport: Callable[..., SlurmSshTransport],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    system = tmp_path / "system"
    write_slurm_profile(system, partition="sys")
    monkeypatch.setattr(
        "runner.transports.slurm_ssh.SYSTEM_PROFILE_ROOT", str(system / "snakemake")
    )

    resolved = await make_transport().resolve_profile()

    assert resolved.partition == "sys"


async def test_resolve_profile_missing_raises_the_prose(
    make_transport: Callable[..., SlurmSshTransport],
) -> None:
    with pytest.raises(ProfileError) as info:
        await make_transport().resolve_profile()

    assert str(info.value) == REASON_PROFILE_MISSING.format(
        name="slurm", host="cluster"
    )


async def test_resolve_profile_malformed_raises_the_prose(
    make_transport: Callable[..., SlurmSshTransport], tmp_path: Path
) -> None:
    path = write_slurm_profile(tmp_path / "xdg")
    path.write_text("- just\n- a list\n")

    with pytest.raises(ProfileError) as info:
        await make_transport().resolve_profile()

    assert str(info.value) == REASON_PROFILE_INVALID.format(
        name="slurm", host="cluster"
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "default-resources:\n  slurm_partition: p\n  slurm_account: a\n",
            ProfileResources("p", "a"),
        ),
        (
            "default-resources:\n  - slurm_partition='q q'\n  - slurm_account=${A}\n",
            ProfileResources("q q", None),
        ),
        (
            'default-resources:\n  - slurm_partition="hi"\n',
            ProfileResources("hi", None),
        ),
        ("jobs: 3\n", ProfileResources(None, None)),
    ],
    ids=["mapping", "quoted-and-unsafe", "double-quoted", "no-resources"],
)
def test_parse_profile_resources(text: str, expected: ProfileResources) -> None:
    assert parse_profile_resources(text) == expected


def test_parse_profile_resources_rejects_a_non_mapping() -> None:
    with pytest.raises(ProfileError):
        parse_profile_resources("- a\n")
