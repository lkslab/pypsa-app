"""`SlurmSshTransport` over the fake `ssh`/`rsync`/Slurm shims, never a real cluster."""

from __future__ import annotations

import asyncio
import getpass
import hashlib
import os
import platform
import shutil
import subprocess
import tarfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from runner import control
from runner.backend import ShellBackend, WorkdirBusyError
from runner.config import RunnerConfig
from runner.envstore import EnvBusyError, EnvInstallError, NoLockfileError
from runner.models import JobCreate
from runner.pixi import PIXI_VERSION, lock_hash
from runner.transport import TransportError
from runner.transports.slurm_ssh import (
    REASON_PIXI_BOOTSTRAP_FAILED,
    REASON_PROFILE_INVALID,
    REASON_PROFILE_MISSING,
    MirrorRules,
    ProfileError,
    ProfileResources,
    SlurmSshTransport,
    install_srun_args,
    parse_profile_resources,
)
from runner.transports.ssh import SshSession, SshTarget
from tests.helpers.git import git
from tests.runner.fakes import write_fake_pixi
from tests.runner.slurm_shim import write_slurm_profile, write_slurm_shims

if TYPE_CHECKING:
    from collections.abc import Callable

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)

JOB_ID = "job-1"


def _rsync_is_gnu() -> bool:
    if shutil.which("rsync") is None:
        return False
    result = subprocess.run(
        ["rsync", "--version"], capture_output=True, text=True, check=False
    )
    first_line = result.stdout.splitlines()[0] if result.stdout else ""
    return first_line.startswith("rsync  version")


needs_gnu_rsync = pytest.mark.skipif(
    not _rsync_is_gnu(), reason="needs GNU rsync's filter semantics"
)


@pytest.fixture
def shim_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = write_slurm_shims(tmp_path / "shims")
    monkeypatch.setenv("PATH", f"{directory}:{os.environ['PATH']}")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    return directory


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    wd = tmp_path / "workdir"
    wd.mkdir()
    git("init", cwd=wd)
    (wd / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    (wd / "pixi.lock").write_text("version: 6\n")
    git("add", "-A", cwd=wd)
    git("commit", "-m", "initial", cwd=wd)
    return wd


@pytest.fixture
def remote_root(tmp_path: Path) -> Path:
    root = tmp_path / "remote"
    root.mkdir()
    return root


@pytest.fixture
def make_transport(
    tmp_path: Path, shim_dir: Path, remote_root: Path
) -> Callable[..., SlurmSshTransport]:
    def _make(**overrides: object) -> SlurmSshTransport:
        target = overrides.pop("target", None) or SshTarget(
            name="cluster", host="cluster", user="u"
        )
        session = SshSession(target, tmp_path / "ssh")  # type: ignore[arg-type]
        kwargs: dict[str, object] = {
            "remote_root": str(remote_root),
            "profile": "slurm",
        }
        kwargs.update(overrides)
        return SlurmSshTransport(session, **kwargs)  # type: ignore[arg-type]

    return _make


def _rctl(mirror: str) -> Path:
    return Path(control.control_dir(mirror, JOB_ID))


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

    pixi = await transport.pixi_path()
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


@pytest.fixture
def live_group() -> subprocess.Popen[bytes]:
    proc = subprocess.Popen(["sleep", "30"], start_new_session=True)
    yield proc
    proc.kill()
    proc.wait()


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
        ["bash", "-c", "trap '' TERM; sleep 30 & wait"], start_new_session=True
    )
    yield proc
    proc.kill()
    proc.wait()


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
    await asyncio.sleep(0.3)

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


# --- ShellBackend over the transport ----------------------------------------


@pytest.fixture
def shell(
    make_transport: Callable[..., SlurmSshTransport], remote_root: Path
) -> ShellBackend:
    pixi_dir = remote_root / ".pixi" / "bin"
    pixi_dir.mkdir(parents=True)
    write_fake_pixi(pixi_dir, sleep=30.0)
    config = RunnerConfig(
        local_runtime="slurm",
        pixi_path=str(pixi_dir / "pixi"),
        cache_dir=str(remote_root / ".cache"),
        launch_timeout=10.0,
    )
    return ShellBackend(make_transport(), config)


async def test_create_queues_a_run_with_its_script_in_the_mirrors_control_dir(
    shell: ShellBackend,
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
) -> None:
    status, created = await shell.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

    assert created is True
    assert status.state == "queued"
    mirror = await make_transport().mirror(str(workdir))
    run_sh = _rctl(mirror) / "run.sh"
    assert f"CTL={_rctl(mirror)}" in run_sh.read_text()
    await shell.cancel(JOB_ID, str(workdir))


async def test_second_create_while_the_first_runs_is_refused(
    shell: ShellBackend, workdir: Path
) -> None:
    await shell.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    for _ in range(100):
        if (await shell.status(JOB_ID, str(workdir))).state == "running":
            break
        await asyncio.sleep(0.2)
    else:
        pytest.fail("the first run never reached running")

    try:
        with pytest.raises(WorkdirBusyError):
            await shell.create("job-2", JobCreate(workdir_path=str(workdir)))
    finally:
        await shell.cancel(JOB_ID, str(workdir))


# --- env store --------------------------------------------------------------

_ARCH = (
    "x86_64" if platform.machine() == "x86_64" else "aarch64"
) + "-unknown-linux-musl"
needs_download_tools = pytest.mark.skipif(
    shutil.which("curl") is None or shutil.which("tar") is None,
    reason="curl and tar are required",
)


class EnvRig:
    """A transport over the shim with a profile, a fake pixi and its call logs."""

    def __init__(self, tmp_path: Path, remote_root: Path, workdir: Path) -> None:
        self.tmp = tmp_path
        self.remote_root = remote_root
        self.workdir = workdir
        self.argv_log = tmp_path / "pixi-argv.log"
        self.calls = tmp_path / "shims" / "calls.log"
        self.hash = lock_hash(workdir)
        self.env_dir = remote_root / "envs" / str(self.hash)

    def place_pixi(self, **kwargs: object) -> None:
        pixi = write_fake_pixi(
            self.tmp,
            argv_log=self.argv_log,
            **kwargs,  # type: ignore[arg-type]
        )
        dest = self.remote_root / ".pixi" / "bin"
        dest.mkdir(parents=True, exist_ok=True)
        shutil.copy(pixi, dest / "pixi")

    def publish_tarball(self, version: str = PIXI_VERSION) -> str:
        stage = self.tmp / "stage"
        stage.mkdir(exist_ok=True)
        pixi = write_fake_pixi(stage, argv_log=self.argv_log, version=version)
        out = self.tmp / "releases" / f"v{version}"
        out.mkdir(parents=True, exist_ok=True)
        with tarfile.open(out / f"pixi-{_ARCH}.tar.gz", "w:gz") as tar:
            tar.add(pixi, arcname="pixi")
        return f"file://{self.tmp / 'releases'}"

    @property
    def sruns(self) -> list[str]:
        if not self.calls.exists():
            return []
        return [x for x in self.calls.read_text().splitlines() if x.startswith("srun ")]


@pytest.fixture
def rig(tmp_path: Path, remote_root: Path, workdir: Path, xdg_profile: None) -> EnvRig:
    return EnvRig(tmp_path, remote_root, workdir)


@pytest.fixture
def xdg_profile(tmp_path: Path, shim_dir: Path) -> None:
    write_slurm_profile(tmp_path / "xdg", partition="std", account="acct")


async def test_ensure_env_first_install_runs_one_srun_and_marks_ready(
    make_transport: Callable[..., SlurmSshTransport], rig: EnvRig
) -> None:
    rig.place_pixi()

    ref = await make_transport().ensure_env(str(rig.workdir))

    (call,) = rig.sruns
    assert "--partition=std" in call
    assert "--account=acct" in call
    cache = f"{rig.remote_root}/.cache/pixi"
    assert f"PIXI_CACHE_DIR={cache}" in call
    assert "install --locked" in rig.argv_log.read_text().splitlines()
    assert f"INSTALL_PWD={rig.env_dir}" in rig.argv_log.read_text().splitlines()
    assert (rig.env_dir / "ready").read_text() == rig.hash
    assert (rig.env_dir / "pixi.lock").read_text() == "version: 6\n"
    assert ref.hash == rig.hash
    assert ref.manifest_path == str(rig.env_dir / "pyproject.toml")
    assert not (rig.remote_root / "envs" / f"{rig.hash}.lock").exists()


async def test_ensure_env_names_pixi_toml_when_the_workdir_has_one(
    make_transport: Callable[..., SlurmSshTransport], rig: EnvRig
) -> None:
    rig.place_pixi()
    (rig.workdir / "pixi.toml").write_text("[project]\n")
    rig.hash = lock_hash(rig.workdir)

    ref = await make_transport().ensure_env(str(rig.workdir))

    assert ref.manifest_path == f"{rig.remote_root}/envs/{rig.hash}/pixi.toml"


async def test_ensure_env_second_call_makes_no_srun(
    make_transport: Callable[..., SlurmSshTransport], rig: EnvRig
) -> None:
    rig.place_pixi()
    transport = make_transport()

    first = await transport.ensure_env(str(rig.workdir))
    second = await transport.ensure_env(str(rig.workdir))

    assert first == second
    assert len(rig.sruns) == 1


async def test_ensure_env_a_different_lock_installs_beside_the_first(
    make_transport: Callable[..., SlurmSshTransport], rig: EnvRig
) -> None:
    rig.place_pixi()
    transport = make_transport()
    first = await transport.ensure_env(str(rig.workdir))
    (rig.workdir / "pixi.lock").write_text("version: 7\n")

    second = await transport.ensure_env(str(rig.workdir))

    assert first.hash != second.hash
    assert len(rig.sruns) == 2
    assert (rig.remote_root / "envs" / first.hash / "ready").exists()
    assert (rig.remote_root / "envs" / second.hash / "ready").exists()


async def test_ensure_env_waits_for_another_writers_ready(
    make_transport: Callable[..., SlurmSshTransport],
    rig: EnvRig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig.place_pixi()
    monkeypatch.setattr("runner.transports.slurm_ssh.POLL_INTERVAL", 0.1)
    lock = rig.remote_root / "envs" / f"{rig.hash}.lock"
    lock.mkdir(parents=True)

    async def finish_elsewhere() -> None:
        await asyncio.sleep(0.3)
        rig.env_dir.mkdir(parents=True)
        (rig.env_dir / "ready").write_text(str(rig.hash))

    other = asyncio.create_task(finish_elsewhere())
    ref = await make_transport().ensure_env(str(rig.workdir))
    await other

    assert ref.hash == rig.hash
    assert rig.sruns == []
    assert lock.is_dir()


async def test_ensure_env_reclaims_a_lock_older_than_the_deadline(
    make_transport: Callable[..., SlurmSshTransport],
    rig: EnvRig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig.place_pixi()
    monkeypatch.setattr("runner.transports.slurm_ssh.POLL_INTERVAL", 0.1)
    monkeypatch.setattr("runner.transports.slurm_ssh.DEADLINE_GRACE", 0)
    lock = rig.remote_root / "envs" / f"{rig.hash}.lock"
    lock.mkdir(parents=True)
    os.utime(lock, (1, 1))

    await make_transport(install_timeout=5).ensure_env(str(rig.workdir))

    assert len(rig.sruns) == 1
    assert (rig.env_dir / "ready").exists()
    assert not lock.exists()


async def test_ensure_env_a_held_lock_past_the_deadline_raises(
    make_transport: Callable[..., SlurmSshTransport],
    rig: EnvRig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig.place_pixi()
    monkeypatch.setattr("runner.transports.slurm_ssh.POLL_INTERVAL", 0.05)
    monkeypatch.setattr("runner.transports.slurm_ssh.DEADLINE_GRACE", 0.3)
    (rig.remote_root / "envs" / f"{rig.hash}.lock").mkdir(parents=True)
    transport = make_transport(install_timeout=0)

    async def fresh(_path: str) -> float:
        return 0.0

    monkeypatch.setattr(transport, "_remote_age", fresh)

    with pytest.raises(EnvBusyError, match="did not finish in time"):
        await transport.ensure_env(str(rig.workdir))

    assert rig.sruns == []


async def test_ensure_env_failed_install_names_the_exit_and_leaves_nothing(
    make_transport: Callable[..., SlurmSshTransport],
    rig: EnvRig,
    shim_dir: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    rig.place_pixi()
    (shim_dir / "srun").write_text("#!/bin/bash\necho boom-tail >&2\nexit 3\n")

    with caplog.at_level("WARNING"), pytest.raises(EnvInstallError) as info:
        await make_transport().ensure_env(str(rig.workdir))

    assert str(info.value) == (
        "pixi install --locked failed for the workflow environment (exit 3)"
    )
    assert "boom-tail" in caplog.text

    assert not rig.env_dir.exists()
    assert not (rig.remote_root / "envs" / f"{rig.hash}.lock").exists()


async def test_ensure_env_timed_out_install_names_the_timeout(
    make_transport: Callable[..., SlurmSshTransport],
    rig: EnvRig,
    shim_dir: Path,
) -> None:
    rig.place_pixi()
    (shim_dir / "srun").write_text("#!/bin/bash\nexec sleep 5\n")

    with pytest.raises(EnvInstallError, match=r"timed out after 1 s\)$"):
        await make_transport(install_timeout=1).ensure_env(str(rig.workdir))

    assert not rig.env_dir.exists()
    assert not (rig.remote_root / "envs" / f"{rig.hash}.lock").exists()


async def test_ensure_env_without_a_lockfile_raises(
    make_transport: Callable[..., SlurmSshTransport], rig: EnvRig
) -> None:
    rig.place_pixi()
    (rig.workdir / "pixi.lock").unlink()

    with pytest.raises(NoLockfileError):
        await make_transport().ensure_env(str(rig.workdir))

    assert rig.sruns == []


async def test_ensure_env_refuses_a_symlinked_lock(
    make_transport: Callable[..., SlurmSshTransport], rig: EnvRig, tmp_path: Path
) -> None:
    rig.place_pixi()
    target = tmp_path / "elsewhere.lock"
    target.write_text("secret\n")
    (rig.workdir / "pixi.lock").unlink()
    (rig.workdir / "pixi.lock").symlink_to(target)

    with pytest.raises(EnvInstallError, match="symlink"):
        await make_transport().ensure_env(str(rig.workdir))

    assert rig.sruns == []


@needs_download_tools
async def test_ensure_env_downloads_a_missing_pixi(
    make_transport: Callable[..., SlurmSshTransport], rig: EnvRig
) -> None:
    base = rig.publish_tarball()

    await make_transport(release_base=base).ensure_env(str(rig.workdir))

    binary = rig.remote_root / ".pixi" / "bin" / "pixi"
    assert binary.stat().st_mode & 0o111
    assert list(binary.parent.iterdir()) == [binary]
    assert (rig.env_dir / "ready").exists()


@needs_download_tools
async def test_ensure_env_redownloads_a_wrong_pixi_version(
    make_transport: Callable[..., SlurmSshTransport], rig: EnvRig
) -> None:
    rig.place_pixi(version="0.1.0")
    base = rig.publish_tarball()

    await make_transport(release_base=base).ensure_env(str(rig.workdir))

    version = await asyncio.to_thread(
        subprocess.run,
        [str(rig.remote_root / ".pixi" / "bin" / "pixi"), "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert version.stdout.strip() == f"pixi {PIXI_VERSION}"


@needs_download_tools
async def test_ensure_env_a_404_download_raises_with_the_version(
    make_transport: Callable[..., SlurmSshTransport], rig: EnvRig
) -> None:
    rig.place_pixi(version="0.1.0")

    with pytest.raises(EnvInstallError) as info:
        await make_transport(release_base=f"file://{rig.tmp / 'none'}").ensure_env(
            str(rig.workdir)
        )

    assert str(info.value) == REASON_PIXI_BOOTSTRAP_FAILED.format(version=PIXI_VERSION)
    assert rig.sruns == []
    assert not rig.argv_log.exists()


async def test_ensure_env_a_configured_cache_dir_wins(
    make_transport: Callable[..., SlurmSshTransport], rig: EnvRig, tmp_path: Path
) -> None:
    rig.place_pixi()
    cache = tmp_path / "cache"

    await make_transport(pixi_cache_dir=str(cache)).ensure_env(str(rig.workdir))

    (call,) = rig.sruns
    assert f"PIXI_CACHE_DIR={cache}" in call
    assert cache.is_dir()


async def test_ensure_env_a_missing_profile_raises_before_any_srun(
    make_transport: Callable[..., SlurmSshTransport], rig: EnvRig
) -> None:
    rig.place_pixi()

    with pytest.raises(ProfileError):
        await make_transport(profile="absent").ensure_env(str(rig.workdir))

    assert rig.sruns == []
    assert not rig.env_dir.exists()


def _ssh_calls(rig: EnvRig) -> list[str]:
    return [x for x in rig.calls.read_text().splitlines() if x.startswith("ssh ")]


async def test_ensure_env_bounds_the_remote_install_with_timeout(
    make_transport: Callable[..., SlurmSshTransport], rig: EnvRig
) -> None:
    rig.place_pixi()

    await make_transport(install_timeout=7).ensure_env(str(rig.workdir))

    assert any("timeout --kill-after=30 7 srun " in call for call in _ssh_calls(rig))


async def test_ensure_env_a_remote_timeout_exit_names_the_timeout(
    make_transport: Callable[..., SlurmSshTransport],
    rig: EnvRig,
    shim_dir: Path,
) -> None:
    rig.place_pixi()
    (shim_dir / "srun").write_text("#!/bin/bash\nexit 124\n")

    with pytest.raises(EnvInstallError, match=r"timed out after 3 s\)$"):
        await make_transport(install_timeout=3).ensure_env(str(rig.workdir))

    assert not rig.env_dir.exists()


async def test_ensure_env_a_sigkilled_install_is_not_reported_as_a_timeout(
    make_transport: Callable[..., SlurmSshTransport],
    rig: EnvRig,
    shim_dir: Path,
) -> None:
    rig.place_pixi()
    (shim_dir / "srun").write_text("#!/bin/bash\nexit 137\n")

    with pytest.raises(EnvInstallError, match=r"\(exit 137\)") as excinfo:
        await make_transport(install_timeout=3).ensure_env(str(rig.workdir))

    assert "timed out" not in str(excinfo.value)


async def test_ensure_env_an_ssh_failure_mid_install_is_not_a_timeout(
    make_transport: Callable[..., SlurmSshTransport],
    rig: EnvRig,
    shim_dir: Path,
) -> None:
    rig.place_pixi()
    (shim_dir / "srun").write_text(
        "#!/bin/bash\necho 'Connection timed out' >&2\nexit 255\n"
    )

    with pytest.raises(TransportError, match="Connection timed out"):
        await make_transport().ensure_env(str(rig.workdir))

    assert not rig.env_dir.exists()
    assert not (rig.remote_root / "envs" / f"{rig.hash}.lock").exists()


async def test_ensure_env_stale_reclaim_is_one_atomic_command(
    make_transport: Callable[..., SlurmSshTransport],
    rig: EnvRig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig.place_pixi()
    monkeypatch.setattr("runner.transports.slurm_ssh.POLL_INTERVAL", 0.1)
    monkeypatch.setattr("runner.transports.slurm_ssh.DEADLINE_GRACE", 0)
    lock = rig.remote_root / "envs" / f"{rig.hash}.lock"
    lock.mkdir(parents=True)
    os.utime(lock, (1, 1))

    await make_transport(install_timeout=5).ensure_env(str(rig.workdir))

    (reclaim,) = [c for c in _ssh_calls(rig) if ".stale." in c]
    assert "stat -c %Y" in reclaim
    assert " mv " in reclaim


async def test_reclaim_leaves_a_fresh_lock_and_takes_a_stale_one(
    make_transport: Callable[..., SlurmSshTransport], rig: EnvRig
) -> None:
    transport = make_transport()
    lock = rig.remote_root / "envs" / f"{rig.hash}.lock"
    lock.mkdir(parents=True)

    assert not await transport._reclaim_stale(str(lock), 60, "tok")
    assert lock.is_dir()

    os.utime(lock, (1, 1))
    assert await transport._reclaim_stale(str(lock), 60, "tok")
    assert not lock.exists()
    assert not list(lock.parent.glob("*.stale.*"))


async def test_ensure_env_a_holder_that_lost_its_lock_touches_nothing(
    make_transport: Callable[..., SlurmSshTransport],
    rig: EnvRig,
    shim_dir: Path,
) -> None:
    rig.place_pixi()
    lock = rig.remote_root / "envs" / f"{rig.hash}.lock"
    (shim_dir / "srun").write_text(
        f"#!/bin/bash\nprintf intruder > {lock}/owner\nexit 0\n"
    )

    with pytest.raises(EnvBusyError, match="lock"):
        await make_transport().ensure_env(str(rig.workdir))

    assert (lock / "owner").read_text() == "intruder"
    assert not (rig.env_dir / "ready").exists()


async def test_ensure_env_a_lost_lock_is_not_released_by_the_old_holder(
    make_transport: Callable[..., SlurmSshTransport],
    rig: EnvRig,
    shim_dir: Path,
) -> None:
    rig.place_pixi()
    lock = rig.remote_root / "envs" / f"{rig.hash}.lock"
    (shim_dir / "srun").write_text(
        f"#!/bin/bash\nprintf intruder > {lock}/owner\nexit 3\n"
    )

    with pytest.raises(EnvInstallError, match="exit 3"):
        await make_transport().ensure_env(str(rig.workdir))

    assert lock.is_dir()
    assert rig.env_dir.is_dir()


async def test_ensure_env_sends_lock_files_byte_for_byte(
    make_transport: Callable[..., SlurmSshTransport], rig: EnvRig
) -> None:
    rig.place_pixi()
    data = b"version: 6\r\nname: x\xe9\xff\r\n"
    (rig.workdir / "pixi.lock").write_bytes(data)
    rig.hash = lock_hash(rig.workdir)
    rig.env_dir = rig.remote_root / "envs" / str(rig.hash)

    await make_transport().ensure_env(str(rig.workdir))

    assert (rig.env_dir / "pixi.lock").read_bytes() == data


async def test_ensure_env_an_unmakeable_envs_dir_fails_fast(
    make_transport: Callable[..., SlurmSshTransport], rig: EnvRig
) -> None:
    rig.place_pixi()
    (rig.remote_root / "envs").write_text("not a directory")

    started = time.monotonic()
    with pytest.raises(TransportError):
        await make_transport().ensure_env(str(rig.workdir))

    assert time.monotonic() - started < 5
    assert rig.sruns == []


async def test_ensure_env_a_bootstrap_transport_failure_propagates_as_transport_error(
    make_transport: Callable[..., SlurmSshTransport],
    rig: EnvRig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = make_transport()
    real = transport._session.run

    async def run(command: str, **kwargs: object) -> object:
        if "WANT_VERSION" in command:
            msg = "ssh timed out after 600s"
            raise TransportError(msg)
        return await real(command, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(transport._session, "run", run)

    with pytest.raises(TransportError, match="ssh timed out"):
        await transport.ensure_env(str(rig.workdir))


def test_install_srun_args_carry_the_profiles_partition_and_account() -> None:
    assert install_srun_args(ProfileResources("p", "a")) == [
        "--ntasks=1",
        "--cpus-per-task=2",
        "--time=60",
        "--job-name=pypsa-app-env",
        "--partition=p",
        "--account=a",
    ]
    assert "--partition=p" not in install_srun_args(ProfileResources(None, None))


# --- collect and the workdir views ------------------------------------------


@pytest.fixture
async def pulled(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> tuple[SlurmSshTransport, Path]:
    """A transport whose run has staged (so `run.sh` is on the mirror)."""
    transport = make_transport()
    await transport.stage(JOB_ID, str(workdir), JobCreate(workdir_path=str(workdir)))
    mirror = Path(await transport.mirror(str(workdir)))
    (_rctl(str(mirror))).mkdir(parents=True, exist_ok=True)
    (_rctl(str(mirror)) / control.RUN_SCRIPT).write_text("#!/bin/bash\n")
    return transport, mirror


async def test_collect_pulls_a_mirror_only_file_keeping_its_mtime(
    pulled: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, mirror = pulled
    output = mirror / "results" / "output.txt"
    output.parent.mkdir(parents=True)
    output.write_text("mirror output")
    mtime = int(time.time()) - 1000
    os.utime(output, (mtime, mtime))

    result = await transport.collect(JOB_ID, str(workdir), None)

    hub_output = workdir / "results" / "output.txt"
    assert hub_output.read_text() == "mirror output"
    assert int(hub_output.stat().st_mtime) == mtime
    assert result.skipped_paths == []


@needs_gnu_rsync
async def test_collect_skips_and_reports_a_path_newer_on_the_hub(
    pulled: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, mirror = pulled
    rel = "results/kept.txt"
    (mirror / rel).parent.mkdir(parents=True)
    (workdir / rel).parent.mkdir(parents=True)
    (mirror / rel).write_text("mirror version")
    (workdir / rel).write_text("hub version")
    now = int(time.time())
    os.utime(mirror / rel, (now - 1000, now - 1000))
    os.utime(workdir / rel, (now, now))

    result = await transport.collect(JOB_ID, str(workdir), None)

    assert (workdir / rel).read_text() == "hub version"
    assert result.skipped_paths == [rel]


@pytest.mark.parametrize("pull", [None, ["data/**", "cutouts/**"]], ids=["all", "pull"])
async def test_collect_never_pulls_a_retrieved_root(
    make_transport: Callable[..., SlurmSshTransport],
    workdir: Path,
    pull: list[str] | None,
) -> None:
    transport = make_transport(
        rules=lambda _wd: MirrorRules(retrieved_roots=("/data", "/cutouts"))
    )
    await transport.stage(JOB_ID, str(workdir), JobCreate(workdir_path=str(workdir)))
    mirror = Path(await transport.mirror(str(workdir)))
    _rctl(str(mirror)).mkdir(parents=True, exist_ok=True)
    (_rctl(str(mirror)) / control.RUN_SCRIPT).write_text("#!/bin/bash\n")
    for rel in ("data/bundle/cutout.nc", "cutouts/europe.nc", "results/out.txt"):
        (mirror / rel).parent.mkdir(parents=True, exist_ok=True)
        (mirror / rel).write_text(rel)

    await transport.collect(JOB_ID, str(workdir), pull)

    assert not (workdir / "data").exists()
    assert not (workdir / "cutouts").exists()
    assert (workdir / "results" / "out.txt").exists() == (pull is None)


@pytest.mark.parametrize("root", ["/data", "/data/"])
async def test_collect_symlink_listing_skips_retrieved_roots(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path, root: str
) -> None:
    transport = make_transport(rules=lambda _wd: MirrorRules(retrieved_roots=(root,)))
    await transport.stage(JOB_ID, str(workdir), JobCreate(workdir_path=str(workdir)))
    mirror = Path(await transport.mirror(str(workdir)))
    _rctl(str(mirror)).mkdir(parents=True, exist_ok=True)
    (_rctl(str(mirror)) / control.RUN_SCRIPT).write_text("#!/bin/bash\n")
    commands: list[str] = []
    real_run = transport._session.run

    async def _recording(command: str, **kwargs: object):
        commands.append(command)
        return await real_run(command, **kwargs)  # type: ignore[arg-type]

    transport._session.run = _recording  # type: ignore[method-assign]

    await transport.collect(JOB_ID, str(workdir), None)

    find = next(c for c in commands if " -type l " in c)
    assert f"-not -path '{mirror}/data/*'" in find


async def test_collect_with_pull_patterns_restricts_what_arrives(
    pulled: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, mirror = pulled
    (mirror / "results").mkdir()
    (mirror / "results" / "output.txt").write_text("kept")
    (mirror / "logs").mkdir()
    (mirror / "logs" / "run.log").write_text("dropped")

    await transport.collect(JOB_ID, str(workdir), ["results/**"])

    assert (workdir / "results" / "output.txt").read_text() == "kept"
    assert not (workdir / "logs").exists()


async def test_collect_never_pulls_git_back(
    pulled: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, mirror = pulled
    assert (mirror / ".git" / "HEAD").exists()
    hub_config = (workdir / ".git" / "config").read_text()
    future = int(time.time()) + 1000
    (mirror / ".git" / "config").write_text("[core]\n\tfsmonitor = planted\n")
    os.utime(mirror / ".git" / "config", (future, future))
    (mirror / ".git" / "planted").write_text("planted")
    (mirror / "out.txt").write_text("mirror output")

    await transport.collect(JOB_ID, str(workdir), None)

    assert (workdir / ".git" / "config").read_text() == hub_config
    assert not (workdir / ".git" / "planted").exists()
    assert (workdir / "out.txt").read_text() == "mirror output"


async def test_collect_dereferences_a_mirror_symlink_with_its_own_mtime(
    pulled: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, mirror = pulled
    target = mirror / "cache_store" / "blob"
    target.parent.mkdir(parents=True)
    target.write_text("cached content")
    now = int(time.time())
    os.utime(target, (now, now))
    link = mirror / "results" / "cached.nc"
    link.parent.mkdir(parents=True)
    link.symlink_to(target)
    link_mtime = now - 5000
    os.utime(link, (link_mtime, link_mtime), follow_symlinks=False)

    await transport.collect(JOB_ID, str(workdir), None)

    hub_file = workdir / "results" / "cached.nc"
    assert hub_file.is_file()
    assert not hub_file.is_symlink()
    assert hub_file.read_text() == "cached content"
    assert int(hub_file.stat().st_mtime) == link_mtime


async def test_restore_symlink_mtimes_skips_a_file_behind_an_outside_symlink(
    pulled: tuple[SlurmSshTransport, Path], workdir: Path, tmp_path: Path
) -> None:
    transport, mirror = pulled
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / "x.nc"
    victim.write_text("victim")
    os.utime(victim, (1000, 1000))
    (workdir / "d").symlink_to(outside)
    referent = mirror / "store" / "blob"
    referent.parent.mkdir()
    referent.write_text("data")
    link = mirror / "d" / "x.nc"
    link.parent.mkdir()
    link.symlink_to(referent)
    os.utime(link, (5000, 5000), follow_symlinks=False)

    # rsync would replace the hub symlink with a real directory, so the
    # guard is driven directly with the file itemized as written.
    await transport._restore_symlink_mtimes(str(mirror), str(workdir), {"d/x.nc"}, ())

    assert victim.read_text() == "victim"
    assert int(victim.stat().st_mtime) == 1000


async def test_collect_leaves_a_hub_only_file_untouched(
    pulled: tuple[SlurmSshTransport, Path], workdir: Path
) -> None:
    transport, _mirror = pulled
    (workdir / "notes.txt").write_text("hub only")

    await transport.collect(JOB_ID, str(workdir), None)

    assert (workdir / "notes.txt").read_text() == "hub only"


async def test_collect_is_a_noop_without_run_sh(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()

    result = await transport.collect("never-created", str(workdir), None)

    assert result.skipped_paths == []


async def test_collect_transport_failure_raises_and_leaves_the_hub_unchanged(
    pulled: tuple[SlurmSshTransport, Path],
    workdir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport, _mirror = pulled
    (workdir / "notes.txt").write_text("before")
    failing = tmp_path / "failing-ssh"
    failing.mkdir()
    (failing / "ssh").write_text(
        "#!/bin/bash\necho 'Host key verification failed.' >&2\nexit 255\n"
    )
    (failing / "ssh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{failing}:{os.environ['PATH']}")

    with pytest.raises(TransportError):
        await transport.collect(JOB_ID, str(workdir), None)

    assert (workdir / "notes.txt").read_text() == "before"


async def test_read_workdir_tail_reads_the_mirror_path_and_none_outside_it(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()
    mirror = Path(await transport.mirror(str(workdir)))
    (mirror / "logs").mkdir(parents=True)
    (mirror / "logs" / "x.log").write_text("0123456789")

    assert await transport.read_workdir_tail(str(workdir), "logs/x.log", 4) == "6789"
    assert await transport.read_workdir_tail(str(workdir), "logs/none.log", 4) is None
    assert await transport.read_workdir_tail(str(workdir), "../x.log", 4) is None
    assert await transport.read_workdir_tail(str(workdir), "/etc/hosts", 4) is None


async def test_workdir_relative_maps_a_symlink_resolved_mirror_prefix(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()
    basename = Path(await transport.mirror(str(workdir))).name

    assert (
        await transport.workdir_relative(
            str(workdir), f"/beegfs/scratch/u/{basename}/logs/x.log"
        )
        == "logs/x.log"
    )
    assert await transport.workdir_relative(str(workdir), "logs/x.log") == "logs/x.log"


async def test_workdir_relative_ignores_a_lookalike_directory_name(
    make_transport: Callable[..., SlurmSshTransport], workdir: Path
) -> None:
    transport = make_transport()
    lookalike = f"{workdir.name}-1a2b3c4d"

    assert (await transport.mirror(str(workdir))).rsplit("/", 1)[1] != lookalike
    assert (
        await transport.workdir_relative(str(workdir), f"/x/{lookalike}/logs/x.log")
        is None
    )


# --- review follow-ups ------------------------------------------------------


async def test_tilde_pixi_cache_dir_resolves_against_the_login_nodes_home(
    make_transport: Callable[..., SlurmSshTransport],
    rig: EnvRig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rig.place_pixi()
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(tmp_path)

    await make_transport(pixi_cache_dir="~/pixi-cache").ensure_env(str(rig.workdir))

    (call,) = rig.sruns
    assert f"PIXI_CACHE_DIR={home}/pixi-cache" in call
    assert (home / "pixi-cache").is_dir()
    assert not (tmp_path / "~").exists()


async def test_ensure_env_ready_check_ignores_a_pypsa_app_segment_in_the_root(
    make_transport: Callable[..., SlurmSshTransport],
    rig: EnvRig,
    tmp_path: Path,
) -> None:
    root = tmp_path / "a" / control.APP_DIR / "remote"
    root.mkdir(parents=True)
    rig.remote_root = root
    rig.place_pixi()
    transport = make_transport(remote_root=str(root))

    first = await transport.ensure_env(str(rig.workdir))
    second = await transport.ensure_env(str(rig.workdir))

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
    [("/data", "/data"), ("/data/", "/data/***")],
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
