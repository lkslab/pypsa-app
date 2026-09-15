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
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import click

from agent.hostcheck import KERNEL_FLOOR, kernel_version, kvm_available
from pypsa_app.backend.process.command import CommandError, run_command, run_git

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger("spike")

REPO_ROOT = Path(__file__).resolve().parent.parent
SPIKE_ROOT = REPO_ROOT / "data" / "spike"
PIXI_CACHE = SPIKE_ROOT / "pixi-cache"
SNAKEMAKE_CACHE = SPIKE_ROOT / "snakemake-cache"
RUNNER_TARBALL = REPO_ROOT / "data" / "sandbox-images" / "runner.tar"
RUNNER_TAG = "pypsa-app-runner:loaded"
GUEST_UID = 1000
SUBMODULE = REPO_ROOT / "workflows" / "pypsa-eur"

# A multi-hour validator run plus two caches and a few clones of the fork.
MIN_FREE_GIB = 60
# sockaddr_un.sun_path on Linux, including the NUL terminator.
UNIX_PATH_MAX = 108
# Where msb keeps its state unless MSB_HOME says otherwise.
DEFAULT_MSB_HOME = Path.home() / ".msb"
REFLINK_FILESYSTEMS = {"btrfs", "xfs"}

KVM_DEVICE = Path("/dev/kvm")


def sandbox_name(job_id: str) -> str:
    """The sandbox a job runs in. Fixed prefix so `ps` can pick out run VMs."""
    return f"run-{job_id}"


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


if __name__ == "__main__":
    cli()
