"""Throwaway driver for the run-VM feasibility spike (Forgejo issue #59).

Replays what `snakedispatch.backend.ShellBackend.create()` does, by hand, but
boots the wrapper inside a named detached microsandbox VM built from the
prototype `runner` image instead of spawning it on the host. Every
observation is made from the host side of the shared tree (the run's control
files, `results/`, `.snakemake/`) plus the SDK's handle API, never from inside
the VM. Nothing here is production code: the run transport that phase 3
builds replaces it.

State lives under `data/spike/` (gitignored): the pixi and snakemake caches
the VMs share, the shadow scratch dirs and the measurement notes.

Run directly (never imported):
    uv run python scripts/spike_run_vm.py preflight
    uv run python scripts/spike_run_vm.py launch WORKDIR --job-id ID --configfile PATH
    uv run python scripts/spike_run_vm.py status WORKDIR --job-id ID
"""

from __future__ import annotations

import asyncio
import csv
import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal, TextIO

import click
from microsandbox import (
    HostPermissions,
    Image,
    MetricsUnavailableError,
    MicrosandboxError,
    MountConfig,
    MountKind,
    Network,
    NetworkProfile,
    PullPolicy,
    RootDisk,
    Sandbox,
    SandboxAlreadyExistsError,
    SandboxHandle,
    SandboxNotFoundError,
    SandboxStatus,
    SecurityProfile,
    StatVirtualization,
)

from agent.hostcheck import KERNEL_FLOOR, kernel_version, kvm_available
from pypsa_app.backend.process.command import CommandError, run_command, run_git
from snakedispatch import control
from snakedispatch.events import RunEvent, parse_events
from snakedispatch.plugin import DEPLOYED_PLUGIN_PATH, plugin_source
from snakedispatch.wrapper import build_wrapper_script

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

logger = logging.getLogger("spike")

REPO_ROOT = Path(__file__).resolve().parent.parent
SPIKE_ROOT = REPO_ROOT / "data" / "spike"
PIXI_CACHE = SPIKE_ROOT / "pixi-cache"
SNAKEMAKE_CACHE = SPIKE_ROOT / "snakemake-cache"
SHADOW_ROOT = SPIKE_ROOT / "shadow"
RUNNER_TARBALL = REPO_ROOT / "data" / "sandbox-images" / "runner.tar"
RUNNER_TAG = "pypsa-app-runner:loaded"
GUEST_UID = 1000
SUBMODULE = REPO_ROOT / "workflows" / "pypsa-eur"

# A multi-hour validator run plus two caches and a few clones of the fork.
MIN_FREE_GIB = 60
# sockaddr_un.sun_path on Linux, including the NUL terminator.
UNIX_PATH_MAX = 108
# Where msb keeps its state unless MSB_HOME says otherwise.
DEFAULT_MSB_HOME = Path.home() / ".microsandbox"
REFLINK_FILESYSTEMS = {"btrfs", "xfs"}

KVM_DEVICE = Path("/dev/kvm")

# Same launch contract as ShellBackend: the wrapper must write its pid within
# this window or the launch is a failure.
LAUNCH_TIMEOUT = 10.0
POLL_INTERVAL = 0.5
STOP_TIMEOUT = 30.0
MAX_TAIL_LIMIT = 1 << 20

# The run's whole guest environment. Nothing from the driver's own process.
GUEST_HOME = "/home/appuser"
GUEST_ENV = {
    "HOME": GUEST_HOME,
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "LANG": "C.UTF-8",
    "PIXI_CACHE_DIR": str(PIXI_CACHE),
    "PYTHONUNBUFFERED": "1",
}

# The scratch that shadows `.pypsa-app` only has to hide a directory name.
APP_DIR_SHADOW_QUOTA_MIB = 16
# The control directory holds the console log and the spike's dd probe.
CONTROL_DIR_QUOTA_MIB = 4096
GIT_DIR = ".git"

DEFAULT_SNAKEMAKE_ARGS = ["--cores", "all", "--keep-going"]

State = Literal["queued", "running", "exited"]
Stream = Literal["console", "events"]


@dataclass(frozen=True, kw_only=True)
class VmSpec:
    """The run VM's size, disk budget and network policy."""

    cpus: int
    memory_mib: int
    rootfs_mib: int
    workdir_quota_mib: int
    cache_quota_mib: int
    no_network: bool
    # None keeps the SDK default (private: host sees 0600/0700 plus an xattr).
    host_permissions: HostPermissions | None
    stat_virtualization: StatVirtualization | None
    # Put the pixi env on the cache mount so pixi can hardlink from its cache.
    detached_envs: bool
    # Keep the driver process alive and attached after launch (crash tests).
    hold: bool
    # Extra read-write binds, guest path -> host path, same quota as the caches.
    binds: tuple[tuple[str, str], ...] = ()


def sandbox_name(job_id: str) -> str:
    """The sandbox a job runs in. Fixed prefix so `ps` can pick out run VMs."""
    return f"run-{job_id}"


# --- preflight -----------------------------------------------------------------


@dataclass(frozen=True, kw_only=True)
class CheckResult:
    """One preflight line. `ok=None` is a warning: reported, never blocking."""

    name: str
    ok: bool | None
    detail: str

    def render(self) -> str:
        verdict = {True: "ok  ", False: "FAIL", None: "warn"}[self.ok]
        return f"{verdict} {self.name}: {self.detail}"


def _check_kvm() -> CheckResult:
    # `os.access` alone is not enough: a sandboxed shell can pass it on a
    # mode 666 node and still be refused at open(), which is what the VMM does.
    if not kvm_available(KVM_DEVICE):
        return CheckResult(
            name="kvm", ok=False, detail=f"{KVM_DEVICE} missing or not rw for this uid"
        )
    try:
        os.close(os.open(KVM_DEVICE, os.O_RDWR))
    except OSError as exc:
        return CheckResult(
            name="kvm", ok=False, detail=f"{KVM_DEVICE} refuses open(O_RDWR): {exc}"
        )
    return CheckResult(name="kvm", ok=True, detail=f"{KVM_DEVICE} opens read-write")


def _check_kernel() -> CheckResult:
    major, minor = kernel_version()
    floor = ".".join(str(n) for n in KERNEL_FLOOR)
    ok = (major, minor) >= KERNEL_FLOOR
    return CheckResult(
        name="kernel", ok=ok, detail=f"{os.uname().release} (floor {floor})"
    )


def _last_line(text: str) -> str:
    lines = [line for line in text.splitlines() if line.strip()]
    return lines[-1].strip() if lines else ""


def _error_line(text: str) -> str:
    """The first line mentioning an error, else the first non-empty line."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for line in lines:
        if "error" in line.lower():
            return line
    return lines[0] if lines else "no output"


def _check_msb_doctor() -> CheckResult:
    result = run_command(["msb", "doctor"], cwd=REPO_ROOT, timeout=60, check=False)
    if result.ok:
        return CheckResult(name="msb doctor", ok=True, detail="exit 0")
    detail = _error_line(result.stderr + result.stdout)
    return CheckResult(
        name="msb doctor", ok=False, detail=f"exit {result.returncode}: {detail}"
    )


def _check_docker_buildx() -> CheckResult:
    result = run_command(
        ["docker", "buildx", "version"], cwd=REPO_ROOT, timeout=30, check=False
    )
    if not result.ok:
        detail = _last_line(result.stderr) or f"exit {result.returncode}"
        return CheckResult(name="docker buildx", ok=False, detail=detail)
    # `buildx version` never talks to the daemon; the build will.
    daemon = run_command(
        ["docker", "info", "--format", "{{.ServerVersion}}"],
        cwd=REPO_ROOT,
        timeout=30,
        check=False,
    )
    if not daemon.ok or not daemon.stdout.strip():
        detail = _last_line(daemon.stderr) or f"exit {daemon.returncode}"
        return CheckResult(name="docker buildx", ok=False, detail=f"daemon: {detail}")
    return CheckResult(
        name="docker buildx",
        ok=True,
        detail=f"{_last_line(result.stdout)}, daemon {daemon.stdout.strip()}",
    )


def _check_submodule() -> CheckResult:
    # An uninitialised submodule is an empty directory, and git would happily
    # answer for the parent checkout from there, so pin the toplevel first.
    fix = "git submodule update --init workflows/pypsa-eur"
    try:
        top = run_git(["rev-parse", "--show-toplevel"], cwd=SUBMODULE, timeout=30)
        sha = run_git(["rev-parse", "HEAD"], cwd=SUBMODULE, timeout=30)
    except CommandError as exc:
        return CheckResult(
            name="pypsa-eur submodule", ok=False, detail=f"{exc}; fix: {fix}"
        )
    if Path(top.stdout.strip()).resolve() != SUBMODULE.resolve():
        return CheckResult(
            name="pypsa-eur submodule", ok=False, detail=f"not initialised; fix: {fix}"
        )
    return CheckResult(name="pypsa-eur submodule", ok=True, detail=sha.stdout.strip())


def _check_free_space() -> CheckResult:
    probe = REPO_ROOT / "data"
    if not probe.is_dir():
        probe = REPO_ROOT
    free_gib = shutil.disk_usage(probe).free / 2**30
    ok = free_gib >= MIN_FREE_GIB
    return CheckResult(
        name="free space",
        ok=ok,
        detail=f"{free_gib:.0f} GiB under {probe} (need {MIN_FREE_GIB})",
    )


def _msb_home() -> Path:
    raw = os.environ.get("MSB_HOME")
    return Path(raw).expanduser().resolve() if raw else DEFAULT_MSB_HOME


def _check_msb_home_length() -> CheckResult:
    home = _msb_home()
    sock = home / "run" / "sandboxes" / ("0" * 24) / "agent.sock"
    length = len(os.fsencode(sock)) + 1
    source = "MSB_HOME" if "MSB_HOME" in os.environ else "default"
    return CheckResult(
        name="msb socket path",
        ok=length <= UNIX_PATH_MAX,
        detail=f"{length} bytes for {sock} ({source}, limit {UNIX_PATH_MAX})",
    )


def _check_reflink() -> CheckResult:
    home = _msb_home()
    probe = home
    while not probe.exists():
        probe = probe.parent
    result = run_command(
        ["stat", "-f", "-c", "%T", str(probe)], cwd=REPO_ROOT, timeout=10, check=False
    )
    fstype = result.stdout.strip()
    if not result.ok or not fstype:
        return CheckResult(name="reflink", ok=None, detail=f"could not stat {probe}")
    ok: bool | None = True if fstype in REFLINK_FILESYSTEMS else None
    return CheckResult(name="reflink", ok=ok, detail=f"{probe} is {fstype}")


PREFLIGHT_CHECKS: tuple[Callable[[], CheckResult], ...] = (
    _check_kvm,
    _check_kernel,
    _check_msb_doctor,
    _check_docker_buildx,
    _check_submodule,
    _check_free_space,
    _check_msb_home_length,
    _check_reflink,
)


# --- control directory ---------------------------------------------------------


def _control_dir(workdir: Path, job_id: str) -> Path:
    return Path(control.control_dir(str(workdir), job_id))


def _control_file(workdir: Path, job_id: str, name: str) -> Path:
    return _control_dir(workdir, job_id) / name


def _require_job(workdir: Path, job_id: str) -> Path:
    """The control dir, or a usage error when `run.sh` (written last) is absent."""
    ctl = _control_dir(workdir, job_id)
    if not (ctl / control.RUN_SCRIPT).is_file():
        msg = f"no such job {job_id!r} under {workdir}"
        raise click.ClickException(msg)
    return ctl


def _read_text(path: Path) -> str | None:
    if not path.is_file():
        return None
    return path.read_text(encoding="utf-8", errors="replace")


def _prepare_control_dir(
    workdir: Path, job_id: str, configfile: str, extra_args: tuple[str, ...]
) -> Path:
    """`ShellBackend.create()` step for step, minus the transport.

    Git probes first, then `git.json`, the plugin as a package, and `run.sh`
    last (mode 0755) so its presence means the job exists. The wrapper text is
    never hand-written: it comes from `build_wrapper_script`.
    """
    ctl = _control_dir(workdir, job_id)
    if (ctl / control.RUN_SCRIPT).exists():
        msg = f"job {job_id!r} already prepared under {workdir}, use destroy first"
        raise click.ClickException(msg)
    try:
        run_git(["rev-parse", "--is-inside-work-tree"], cwd=workdir, timeout=30)
        sha = run_git(["rev-parse", "HEAD"], cwd=workdir, timeout=30).stdout.strip()
        porcelain = run_git(["status", "--porcelain"], cwd=workdir, timeout=300)
    except CommandError as exc:
        msg = f"workdir is not a usable git checkout: {workdir}: {exc}"
        raise click.ClickException(msg) from exc
    dirty = any(line.strip() for line in porcelain.stdout.splitlines())

    ctl.mkdir(parents=True, exist_ok=True)
    (ctl / control.GIT_FILE).write_text(json.dumps({"sha": sha, "dirty": dirty}))

    plugin_path = ctl / control.PLUGIN_DIR / DEPLOYED_PLUGIN_PATH
    plugin_path.parent.mkdir(parents=True, exist_ok=True)
    plugin_path.write_text(plugin_source())

    SNAKEMAKE_CACHE.mkdir(parents=True, exist_ok=True)
    PIXI_CACHE.mkdir(parents=True, exist_ok=True)
    script = build_wrapper_script(
        pixi_path="pixi",
        control_dir=str(ctl),
        configfile=configfile,
        snakemake_args=[*DEFAULT_SNAKEMAKE_ARGS, *extra_args],
        cache_dir=str(SNAKEMAKE_CACHE),
    )
    run_sh = ctl / control.RUN_SCRIPT
    run_sh.write_text(script)
    run_sh.chmod(0o755)
    logger.info("control dir prepared", extra={"job_id": job_id, "ctl": str(ctl)})
    return ctl


def _wait_for_pid(workdir: Path, job_id: str) -> float:
    """Seconds until the wrapper's pid file appears, or a ClickException."""
    pid_path = _control_file(workdir, job_id, control.PID_FILE)
    started = time.monotonic()
    while time.monotonic() - started < LAUNCH_TIMEOUT:
        if pid_path.is_file() and pid_path.read_text().strip():
            return time.monotonic() - started
        time.sleep(POLL_INTERVAL)
    msg = "pid file never appeared"
    raise click.ClickException(msg)


def _job_state(workdir: Path, job_id: str) -> tuple[State, int | None]:
    """`ShellBackend.status` without the liveness probe: files only.

    The guest pid is diagnostic; the driver never signals anything from it.
    """
    exit_text = _read_text(_control_file(workdir, job_id, control.EXIT_FILE))
    if exit_text is not None and exit_text.strip():
        return "exited", int(exit_text.strip())
    pid_text = _read_text(_control_file(workdir, job_id, control.PID_FILE))
    if pid_text is not None and pid_text.strip():
        return "running", None
    return "queued", None


# --- sandbox -------------------------------------------------------------------


def _volumes(workdir: Path, job_id: str, spec: VmSpec) -> dict[str, MountConfig]:
    """The run VM's mount table, guest path -> host bind.

    The workdir at its real path, `.pypsa-app` hidden behind an empty scratch
    with only this run's control directory bound back in, `.git` read-only,
    and the two shared caches at their real paths.
    """
    shadow = SHADOW_ROOT / job_id / "app_dir"
    shadow.mkdir(parents=True, exist_ok=True)
    ctl = _control_dir(workdir, job_id)
    hp = spec.host_permissions
    sv = spec.stat_virtualization
    # The SDK refuses a mount owner together with stat_virtualization=OFF.
    owner = None if sv is StatVirtualization.OFF else GUEST_UID
    return {
        str(workdir): MountConfig(
            kind=MountKind.BIND,
            bind=str(workdir),
            quota_mib=spec.workdir_quota_mib,
            override_uid=owner,
            override_gid=owner,
            host_permissions=hp,
            stat_virtualization=sv,
        ),
        str(workdir / control.APP_DIR): MountConfig(
            kind=MountKind.BIND,
            bind=str(shadow),
            quota_mib=APP_DIR_SHADOW_QUOTA_MIB,
            noexec=True,
            nosuid=True,
            nodev=True,
        ),
        str(ctl): MountConfig(
            kind=MountKind.BIND,
            bind=str(ctl),
            quota_mib=CONTROL_DIR_QUOTA_MIB,
            host_permissions=hp,
            stat_virtualization=sv,
        ),
        str(workdir / GIT_DIR): MountConfig(
            kind=MountKind.BIND,
            bind=str(workdir / GIT_DIR),
            readonly=True,
            noexec=True,
            nosuid=True,
            nodev=True,
        ),
        str(PIXI_CACHE): MountConfig(
            kind=MountKind.BIND,
            bind=str(PIXI_CACHE),
            quota_mib=spec.cache_quota_mib,
            host_permissions=hp,
            stat_virtualization=sv,
        ),
        str(SNAKEMAKE_CACHE): MountConfig(
            kind=MountKind.BIND,
            bind=str(SNAKEMAKE_CACHE),
            quota_mib=spec.cache_quota_mib,
            host_permissions=hp,
            stat_virtualization=sv,
        ),
        **{
            guest: MountConfig(
                kind=MountKind.BIND,
                bind=host,
                quota_mib=spec.cache_quota_mib,
                host_permissions=hp,
                stat_virtualization=sv,
            )
            for guest, host in spec.binds
        },
    }


async def _load_runner_image() -> None:
    if not RUNNER_TARBALL.is_file():
        msg = (
            f"runner tarball missing: {RUNNER_TARBALL} "
            "(bash scripts/build_sandbox_images.sh runner)"
        )
        raise click.ClickException(msg)
    started = time.monotonic()
    await Image.load(str(RUNNER_TARBALL), tag=RUNNER_TAG)
    handle = await Image.get(RUNNER_TAG)
    logger.info(
        "runner image loaded in %.1fs, digest %s",
        time.monotonic() - started,
        handle.manifest_digest,
    )


async def _launch(workdir: Path, job_id: str, spec: VmSpec) -> None:
    await _load_runner_image()
    volumes = _volumes(workdir, job_id, spec)
    env = dict(GUEST_ENV)
    if spec.detached_envs:
        # pixi 0.69 reads the cache location from this variable; the
        # detached-environments switch itself is a config.toml key.
        env["PIXI_CACHE_DETACHED_ENVIRONMENTS_DIR"] = str(PIXI_CACHE / "envs")
    network = (
        Network.none()
        if spec.no_network
        else Network.from_profiles(NetworkProfile.PUBLIC)
    )
    name = sandbox_name(job_id)
    boot_started = time.monotonic()
    try:
        sandbox = await Sandbox.create(
            name,
            image=Image.oci(RUNNER_TAG, root_disk=RootDisk.managed(spec.rootfs_mib)),
            cpus=spec.cpus,
            memory=spec.memory_mib,
            detached=True,
            ephemeral=False,
            replace=False,
            user=f"{GUEST_UID}:{GUEST_UID}",
            security=SecurityProfile.RESTRICTED,
            workdir=str(workdir),
            network=network,
            env=env,
            volumes=volumes,
            max_duration=None,
            idle_timeout=None,
            pull_policy=PullPolicy.NEVER,
        )
    except SandboxAlreadyExistsError as exc:
        msg = "job already launched, use destroy first"
        raise click.ClickException(msg) from exc
    boot_seconds = time.monotonic() - boot_started
    logger.info("sandbox %s booted in %.1fs", name, boot_seconds)

    # The wrapper daemonises inside the guest so this exec session returns at
    # once and the driver may exit; detached=True keeps the VM alive.
    run_sh = str(_control_file(workdir, job_id, control.RUN_SCRIPT))
    start = f"setsid bash {shlex.quote(run_sh)} </dev/null >/dev/null 2>&1 &"
    out = await sandbox.shell(start, cwd=str(workdir), timeout=30)
    if not out.success:
        msg = (
            f"starting the wrapper failed (exit {out.exit_code}): "
            f"{out.stderr_text.strip()}"
        )
        raise click.ClickException(msg)
    pid_seconds = await asyncio.to_thread(_wait_for_pid, workdir, job_id)
    logger.info("pid file appeared %.1fs after the wrapper started", pid_seconds)
    click.echo(name)
    click.echo(f"boot_seconds {boot_seconds:.2f}")
    click.echo(f"pid_seconds {pid_seconds:.2f}")
    if spec.hold:
        # Stay attached with the Sandbox object alive so a SIGKILL of this
        # process is the launcher-crash scenario, not a clean detach.
        click.echo(f"holding pid {os.getpid()}", err=True)
        await asyncio.Event().wait()
    await sandbox.detach()


async def _handle_or_none(job_id: str) -> SandboxHandle | None:
    try:
        return await Sandbox.get(sandbox_name(job_id))
    except SandboxNotFoundError:
        return None


def _fmt_ts(value: float | None) -> str:
    return f"{value:.3f}" if value is not None else "-"


async def _status(workdir: Path, job_id: str) -> None:
    _require_job(workdir, job_id)
    state, exit_code = _job_state(workdir, job_id)
    click.echo(f"state {state}")
    click.echo(f"exit_code {exit_code if exit_code is not None else '-'}")
    handle = await _handle_or_none(job_id)
    if handle is None:
        click.echo("sandbox absent")
        return
    click.echo(f"sandbox_status {handle.status.value}")
    click.echo(f"sandbox_id {handle.id}")
    click.echo(f"sandbox_created_at {_fmt_ts(handle.created_at)}")


def _tail(workdir: Path, job_id: str, stream: Stream, offset: int, limit: int) -> None:
    """One chunk, cut at the last newline while the job is still running."""
    _require_job(workdir, job_id)
    state, _ = _job_state(workdir, job_id)
    path = _control_file(workdir, job_id, control.STREAM_FILES[stream])
    raw = b""
    if path.is_file():
        with path.open("rb") as f:
            f.seek(offset)
            raw = f.read(max(0, min(limit, MAX_TAIL_LIMIT)))
    if state == "exited":
        kept = raw
    else:
        newline_at = raw.rfind(b"\n")
        kept = b"" if newline_at == -1 else raw[: newline_at + 1]
    sys.stdout.buffer.write(kept)
    sys.stdout.buffer.flush()
    click.echo(f"next_offset {offset + len(kept)}", err=True)
    click.echo(f"exited {state == 'exited'}", err=True)


async def _ps() -> None:
    cursor: str | None = None
    while True:
        page = await Sandbox.list_with(cursor=cursor)
        for handle in page.sandboxes:
            if handle.name.startswith("run-"):
                click.echo(
                    f"{handle.name} {handle.status.value} {handle.id} "
                    f"{_fmt_ts(handle.created_at)}"
                )
        cursor = page.next_cursor
        if cursor is None:
            return


async def _connect(job_id: str) -> Sandbox:
    handle = await Sandbox.get(sandbox_name(job_id))
    return await handle.connect(timeout=30)


async def _exec_in_guest(job_id: str, script: str, exec_timeout: float) -> int:
    """Run `script` under /bin/sh in the guest, relaying its streams."""
    sandbox = await _connect(job_id)
    out = await sandbox.exec("/bin/sh", ["-c", script], timeout=exec_timeout)
    sys.stdout.buffer.write(out.stdout_bytes)
    sys.stdout.buffer.flush()
    if out.stderr_bytes:
        sys.stderr.buffer.write(out.stderr_bytes)
        sys.stderr.buffer.flush()
    return out.exit_code


REATTACH_PROBE = "cat /proc/loadavg && ps -eo pid,pgid,etime,cmd | grep -c snakemake"


async def _reattach(job_id: str) -> None:
    sandbox = await _connect(job_id)
    click.echo(f"owns_lifecycle {await sandbox.owns_lifecycle}")
    out = await sandbox.exec("/bin/sh", ["-c", REATTACH_PROBE], timeout=30)
    click.echo(out.stdout_text.rstrip("\n"))
    if out.stderr_text:
        click.echo(out.stderr_text.rstrip("\n"), err=True)
    click.echo(f"probe_exit {out.exit_code}")


def _locks_state(workdir: Path) -> str:
    locks = workdir / ".snakemake" / "locks"
    if not locks.is_dir():
        return "absent"
    return "empty" if not any(locks.iterdir()) else "held"


async def _cancel(workdir: Path, job_id: str, *, force: bool) -> None:
    _require_job(workdir, job_id)
    handle = await Sandbox.get(sandbox_name(job_id))
    started = time.monotonic()
    if force:
        await handle.kill(timeout=STOP_TIMEOUT)
    else:
        await handle.stop(timeout=STOP_TIMEOUT)
    handle = await handle.refresh()
    elapsed = time.monotonic() - started
    click.echo(f"sandbox_status {handle.status.value}")
    click.echo(f"stop_seconds {elapsed:.2f}")
    _, exit_code = _job_state(workdir, job_id)
    click.echo(f"exitcode_written {exit_code is not None}")
    click.echo(f"snakemake_locks {_locks_state(workdir)}")


async def _destroy(job_id: str) -> None:
    handle = await _handle_or_none(job_id)
    if handle is None:
        click.echo("sandbox absent")
    else:
        await handle.destroy(force=True, timeout=STOP_TIMEOUT)
        click.echo(f"destroyed {sandbox_name(job_id)}")
    shadow = SHADOW_ROOT / job_id
    if shadow.is_dir():
        shutil.rmtree(shadow)


METRICS_COLUMNS = (
    "timestamp_ms",
    "cpu_percent",
    "memory_bytes",
    "memory_host_resident_bytes",
    "disk_read_bytes",
    "disk_write_bytes",
    "net_rx_bytes",
    "net_tx_bytes",
    "upper_used_bytes",
    "uptime_ms",
)

LIVE_STATUSES = (SandboxStatus.STARTING, SandboxStatus.RUNNING)


async def _metrics(job_id: str, f: TextIO, interval: float, *, header: bool) -> None:
    """One `SandboxMetrics` row per interval until the sandbox stops."""
    writer = csv.writer(f)
    if header:
        writer.writerow(METRICS_COLUMNS)
        f.flush()
    while True:
        handle = await _handle_or_none(job_id)
        if handle is None or handle.status not in LIVE_STATUSES:
            status = handle.status.value if handle is not None else "absent"
            logger.info("sandbox is %s, metrics sampling ends", status)
            return
        try:
            m = await handle.metrics()
        except MetricsUnavailableError:
            logger.warning("metrics unavailable this tick", exc_info=True)
        else:
            writer.writerow(
                [
                    f"{m.timestamp_ms:.0f}",
                    f"{m.cpu_percent:.2f}",
                    m.memory_bytes,
                    m.memory_host_resident_bytes,
                    m.disk_read_bytes,
                    m.disk_write_bytes,
                    m.net_rx_bytes,
                    m.net_tx_bytes,
                    m.upper_used_bytes,
                    m.uptime_ms,
                ]
            )
            f.flush()
        await asyncio.sleep(interval)


def _bare(workdir: Path, job_id: str) -> None:
    """The throughput baseline: the same wrapper spawned on the host.

    Mirrors `ProcessTransport.spawn_detached`: `bash run.sh` in its own
    session with stdio on devnull, `PIXI_CACHE_DIR` pointed at the same cache
    the VMs use.
    """
    run_sh = _control_file(workdir, job_id, control.RUN_SCRIPT)
    bash = shutil.which("bash")
    if bash is None:
        msg = "bash not found on PATH"
        raise click.ClickException(msg)
    proc = subprocess.Popen(  # noqa: S603 argv is fixed, the script path is ours
        [bash, str(run_sh)],
        cwd=workdir,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env={**os.environ, "PIXI_CACHE_DIR": str(PIXI_CACHE)},
    )
    pid_seconds = _wait_for_pid(workdir, job_id)
    click.echo(f"host_pid {proc.pid}")
    click.echo(f"pid_seconds {pid_seconds:.2f}")


# --- measurements over events.jsonl -----------------------------------------------


def _parse_ts(value: str) -> float:
    return datetime.fromisoformat(value).timestamp()


def _read_events(workdir: Path, job_id: str) -> list[RunEvent]:
    path = _control_file(workdir, job_id, control.EVENTS_LOG)
    text = _read_text(path)
    return parse_events(text) if text else []


def _rules(workdir: Path, job_id: str, top: int) -> None:
    """Per-rule durations from job_started to job_finished, slowest first.

    Plus the wall clock the control files record (pid mtime to exitcode mtime)
    and the span of the events file, so bare and VM runs compare like for like.
    """
    events = _read_events(workdir, job_id)
    rule_of: dict[int, str] = {}
    started: dict[int, float] = {}
    finished: dict[int, float] = {}
    for ev in events:
        kind = ev.get("event")
        if kind == "job_info":
            rule_of[int(ev["jobid"])] = str(ev.get("rule"))
        elif kind == "job_started":
            for jobid in ev.get("jobs") or []:
                started.setdefault(int(jobid), _parse_ts(ev["ts"]))
        elif kind == "job_finished":
            finished[int(ev["jobid"])] = _parse_ts(ev["ts"])
    rows = sorted(
        (
            (finished[j] - started[j], rule_of.get(j, "?"), j)
            for j in finished
            if j in started
        ),
        reverse=True,
    )
    pid_path = _control_file(workdir, job_id, control.PID_FILE)
    exit_path = _control_file(workdir, job_id, control.EXIT_FILE)
    if pid_path.is_file() and exit_path.is_file():
        wall = exit_path.stat().st_mtime - pid_path.stat().st_mtime
        click.echo(f"wall_seconds {wall:.1f}")
    if events:
        span = _parse_ts(events[-1]["ts"]) - _parse_ts(events[0]["ts"])
        click.echo(f"events_span_seconds {span:.1f}")
        first = next((e for e in events if e.get("event") == "workflow_started"), None)
        if first is not None and pid_path.is_file():
            setup = _parse_ts(first["ts"]) - pid_path.stat().st_mtime
            click.echo(f"setup_seconds {setup:.1f}")
    click.echo(f"jobs_finished {len(finished)}")
    for duration, rule, jobid in rows[:top]:
        click.echo(f"{duration:8.1f}s  {rule} (job {jobid})")


def _output_visible(workdir: Path, rel: str) -> bool:
    path = workdir / rel
    if path.is_dir():
        return True
    try:
        return path.stat().st_size > 0
    except OSError:
        return False


def _visibility(workdir: Path, job_id: str, out: Path, timeout_s: float) -> None:
    """Host-side lag between a job_finished event and its outputs being readable.

    Polls the events file once a second. A job's clock starts when its
    job_finished line is first seen on the host and stops when every declared
    output exists with non-zero size. Ends once the run has exited and nothing
    is pending.
    """
    outputs_of: dict[int, list[str]] = {}
    rule_of: dict[int, str] = {}
    seen_finished: dict[int, float] = {}
    resolved: set[int] = set()
    max_lag = 0.0
    with out.open("w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["jobid", "rule", "outputs", "lag_seconds"])
        while True:
            now = time.monotonic()
            for ev in _read_events(workdir, job_id):
                kind = ev.get("event")
                if kind == "job_info":
                    jobid = int(ev["jobid"])
                    raw = ev.get("output") or []
                    outputs_of[jobid] = [str(p) for p in raw]
                    rule_of[jobid] = str(ev.get("rule"))
                elif kind == "job_finished":
                    seen_finished.setdefault(int(ev["jobid"]), now)
            for jobid, t0 in seen_finished.items():
                if jobid in resolved:
                    continue
                outputs = outputs_of.get(jobid, [])
                if all(_output_visible(workdir, rel) for rel in outputs):
                    lag = time.monotonic() - t0
                    resolved.add(jobid)
                    max_lag = max(max_lag, lag)
                    writer.writerow(
                        [jobid, rule_of.get(jobid, "?"), len(outputs), f"{lag:.2f}"]
                    )
                    f.flush()
                elif time.monotonic() - t0 > timeout_s:
                    resolved.add(jobid)
                    missing = [r for r in outputs if not _output_visible(workdir, r)]
                    writer.writerow(
                        [
                            jobid,
                            rule_of.get(jobid, "?"),
                            len(outputs),
                            f"timeout:{missing}",
                        ]
                    )
                    f.flush()
                    logger.warning("job %s outputs never appeared: %s", jobid, missing)
            state, _ = _job_state(workdir, job_id)
            if state == "exited" and len(resolved) == len(seen_finished):
                break
            time.sleep(1.0)
    click.echo(f"jobs {len(resolved)}")
    click.echo(f"max_lag_seconds {max_lag:.2f}")


# --- cli -----------------------------------------------------------------------


def _run(name: str, coro: Coroutine[object, object, None]) -> None:
    """Drive one async subcommand, rendering SDK failures uniformly."""
    try:
        asyncio.run(coro)
    except MicrosandboxError as exc:
        msg = f"{name} failed: {type(exc).__name__}: {exc}"
        raise click.ClickException(msg) from exc


def _workdir_arg(value: str) -> Path:
    path = Path(value).resolve()
    if not path.is_dir():
        msg = f"workdir is not a directory: {path}"
        raise click.BadParameter(msg)
    return path


workdir_argument = click.argument("workdir", type=_workdir_arg)
job_id_option = click.option("--job-id", required=True, type=control.validate_job_id)


@click.group()
@click.option("-v", "--verbose", is_flag=True, help="Debug logging on stderr.")
def cli(*, verbose: bool) -> None:
    """Drive one PyPSA-Eur run inside a microsandbox VM and observe it."""
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(message)s",
    )


@cli.command()
def preflight() -> None:
    """Check the host can build the runner image and boot VMs."""
    results = [check() for check in PREFLIGHT_CHECKS]
    for result in results:
        click.echo(result.render())
    failed = [r.name for r in results if r.ok is False]
    if failed:
        msg = f"preflight failed: {failed[0]}"
        raise click.ClickException(msg)


@cli.command()
@workdir_argument
@job_id_option
@click.option("--configfile", required=True, help="Config path relative to WORKDIR.")
@click.option("--arg", "args", multiple=True, help="Extra snakemake argument.")
@click.option("--cpus", default=8, show_default=True)
@click.option("--memory-mib", default=16384, show_default=True)
@click.option("--rootfs-mib", default=8192, show_default=True)
@click.option("--workdir-quota-mib", default=51200, show_default=True)
@click.option("--cache-quota-mib", default=51200, show_default=True)
@click.option("--no-network", is_flag=True, help="Network none instead of public.")
@click.option(
    "--host-permissions",
    type=click.Choice(["private", "mirror"]),
    default=None,
    help="virtio-fs host permission policy for every bind (default: SDK default).",
)
@click.option(
    "--detached-envs",
    is_flag=True,
    help="PIXI_DETACHED_ENVIRONMENTS under the pixi cache mount.",
)
@click.option(
    "--stat-virtualization",
    type=click.Choice(["strict", "relaxed", "off"]),
    default=None,
    help="virtio-fs stat virtualisation policy for every bind (default: SDK default).",
)
@click.option("--hold", is_flag=True, help="Stay attached after launch.")
@click.option(
    "--bind",
    "binds",
    multiple=True,
    metavar="GUEST=HOST",
    help="Extra rw bind (host dir is created), repeatable.",
)
def launch(  # noqa: PLR0913 one option per knob the spike varies
    *,
    workdir: Path,
    job_id: str,
    configfile: str,
    args: tuple[str, ...],
    cpus: int,
    memory_mib: int,
    rootfs_mib: int,
    workdir_quota_mib: int,
    cache_quota_mib: int,
    no_network: bool,
    host_permissions: str | None,
    stat_virtualization: str | None,
    detached_envs: bool,
    hold: bool,
    binds: tuple[str, ...],
) -> None:
    """Prepare the control dir, boot the VM and start the wrapper in it."""
    parsed_binds: list[tuple[str, str]] = []
    for item in binds:
        guest, sep, host = item.partition("=")
        if not sep or not guest.startswith("/"):
            msg = f"--bind wants GUEST=HOST with an absolute guest path: {item!r}"
            raise click.BadParameter(msg)
        host_path = Path(host).resolve()
        host_path.mkdir(parents=True, exist_ok=True)
        parsed_binds.append((guest, str(host_path)))
    spec = VmSpec(
        cpus=cpus,
        memory_mib=memory_mib,
        rootfs_mib=rootfs_mib,
        workdir_quota_mib=workdir_quota_mib,
        cache_quota_mib=cache_quota_mib,
        no_network=no_network,
        host_permissions=(
            HostPermissions(host_permissions) if host_permissions else None
        ),
        stat_virtualization=(
            StatVirtualization(stat_virtualization) if stat_virtualization else None
        ),
        detached_envs=detached_envs,
        hold=hold,
        binds=tuple(parsed_binds),
    )
    _prepare_control_dir(workdir, job_id, configfile, args)
    _run("launch", _launch(workdir, job_id, spec))


@cli.command()
@workdir_argument
@job_id_option
def status(workdir: Path, job_id: str) -> None:
    """The run's state from its control files plus the SDK handle."""
    _run("status", _status(workdir, job_id))


@cli.command()
@workdir_argument
@job_id_option
@click.option("--stream", type=click.Choice(["console", "events"]), default="console")
@click.option("--offset", default=0, show_default=True)
@click.option("--limit", default=65536, show_default=True)
def tail(workdir: Path, job_id: str, stream: Stream, offset: int, limit: int) -> None:
    """One byte-offset chunk of the console or events log."""
    _tail(workdir, job_id, stream, offset, limit)


@cli.command()
def ps() -> None:
    """Every `run-*` sandbox the runtime knows: name status id created_at."""
    _run("ps", _ps())


@cli.command()
@job_id_option
def reattach(job_id: str) -> None:
    """Connect to the run's VM from this fresh process and probe it."""
    _run("reattach", _reattach(job_id))


@cli.command(name="exec", context_settings={"ignore_unknown_options": True})
@job_id_option
@click.option("--timeout", default=600.0, show_default=True)
@click.argument("script", nargs=-1, required=True)
def exec_(job_id: str, timeout: float, script: tuple[str, ...]) -> None:
    """Run a shell snippet inside the run's VM (for the measurements)."""
    code = 0

    async def go() -> None:
        nonlocal code
        code = await _exec_in_guest(job_id, " ".join(script), timeout)

    _run("exec", go())
    sys.exit(code)


@cli.command()
@workdir_argument
@job_id_option
@click.option("--force", is_flag=True, help="kill() instead of stop().")
def cancel(workdir: Path, job_id: str, *, force: bool) -> None:
    """Stop the run by stopping its named sandbox, then report what is left."""
    _run("cancel", _cancel(workdir, job_id, force=force))


@cli.command()
@job_id_option
def destroy(job_id: str) -> None:
    """Remove the run's sandbox and its shadow scratch."""
    _run("destroy", _destroy(job_id))


@cli.command()
@job_id_option
@click.option("--out", required=True, type=click.Path(path_type=Path))
@click.option("--interval", default=60.0, show_default=True)
def metrics(job_id: str, out: Path, interval: float) -> None:
    """Append one metrics row per interval to OUT until the sandbox stops."""
    out.parent.mkdir(parents=True, exist_ok=True)
    header = not out.exists() or out.stat().st_size == 0
    with out.open("a", newline="") as f:
        _run("metrics", _metrics(job_id, f, interval, header=header))


@cli.command()
@workdir_argument
@job_id_option
@click.option("--configfile", required=True, help="Config path relative to WORKDIR.")
@click.option("--arg", "args", multiple=True, help="Extra snakemake argument.")
def bare(workdir: Path, job_id: str, configfile: str, args: tuple[str, ...]) -> None:
    """The same run on the host, no VM: the throughput baseline."""
    _prepare_control_dir(workdir, job_id, configfile, args)
    _bare(workdir, job_id)


@cli.command()
@workdir_argument
@job_id_option
@click.option("--top", default=5, show_default=True)
def rules(workdir: Path, job_id: str, top: int) -> None:
    """Wall clock and the slowest rules, from the control files and events."""
    _rules(workdir, job_id, top)


@cli.command()
@workdir_argument
@job_id_option
@click.option("--out", required=True, type=click.Path(path_type=Path))
@click.option("--timeout", "timeout_s", default=60.0, show_default=True)
def visibility(workdir: Path, job_id: str, out: Path, timeout_s: float) -> None:
    """Poll the host for each finished job's outputs and record the lag."""
    _visibility(workdir, job_id, out, timeout_s)


if __name__ == "__main__":
    cli()
