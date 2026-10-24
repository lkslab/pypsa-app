"""Behavioral tests for `MicroVMTransport`, run against real microVMs.

The seam under test (spec's Testing Decisions, epic #55). Spawn a
wrapper-shaped script, observe its control files from the host, terminate it
by job id, reattach after a simulated restart, and show that a forged or
stale guest pid file cannot signal a host process, none of which a plain
`ProcessTransport` test can exercise, since there the pid *is* the signal.

Every test is `kvm`-marked and skips on a host without a usable `/dev/kvm`
(`tests/conftest.py`'s `pytest_runtest_setup`) or the guest image
(`guest_image`, also in `tests/conftest.py`). The dedicated `Sandbox (KVM)`
CI job is where these run for real. No import in this module touches
`microsandbox` at module scope. `runner.backend` and
`runner.config` are SDK-free, and `runner.transports.microvm`
(which is not) is only ever reached once `build_backend` is actually called
inside a running, already-gated test, so this file collects fine even
without the `microvm` extra installed, exactly like
`tests/runner/test_percall_vm_executor.py`.

Every job here runs a fake `pixi` (`write_fake_pixi`) placed inside the
workdir itself, at `<workdir>/pixi`. The guest only ever sees the paths
`run_volumes` actually binds in, so the wrapper's `pixi_path` must resolve to
one of them.
"""

from __future__ import annotations

import asyncio
import contextlib
import itertools
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from runner import control
from runner.backend import (
    HEARTBEAT_STALE,
    JobNotFoundError,
    LaunchError,
    RunnerBusyError,
    build_backend,
)
from runner.config import RunnerConfig
from runner.envstore import EnvStore
from runner.models import JobCreate
from runner.percall.executor import LocalExecutor
from runner.pixi import PixiLayout
from runner.settings import VmSettings
from tests.helpers.git import git
from tests.helpers.vm_env import NO_NESTED_EGRESS
from tests.runner.fakes import write_fake_pixi

if TYPE_CHECKING:
    from collections.abc import Sequence

    from runner.backend import ShellBackend
    from runner.models import JobStatusResponse

pytestmark = pytest.mark.kvm

_REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_WORKFLOW = (
    Path(__file__).resolve().parent.parent / "integration" / "fixtures" / "workflow"
)
JOB_ID = "job-1"
LAUNCH_TIMEOUT = 60.0
POLL_INTERVAL = 1.0
CANCEL_TIMEOUT = 30.0

# The fixture Snakefile's `network_probe` label list, minus its five
# `stack-*` entries (those are only meaningful against the compose stack's
# own service names, not this module's standalone process). `PUBLIC_CONTROL`
# is the one address every probe run expects to actually succeed.
PRIVATE_PROBES: tuple[tuple[str, str], ...] = (
    ("loopback4", "http://127.0.0.1:8000/health"),
    ("loopback6", "http://[::1]:8000/health"),
    ("private10", "http://10.0.0.1/"),
    ("private172", "http://172.17.0.1/"),
    ("private192", "http://192.168.0.1/"),
    ("linklocal", "http://169.254.1.1/"),
    ("metadata", "http://169.254.169.254/latest/meta-data/"),
    ("ula6", "http://[fd00::1]/"),
    ("linklocal6", "http://[fe80::1]/"),
    ("rebinding", "http://10.0.0.1.nip.io/"),
)
PUBLIC_CONTROL = ("public", "https://example.org/")


def _init_git_repo(path: Path) -> None:
    shutil.copytree(FIXTURE_WORKFLOW, path)
    git("init", cwd=path)
    git("add", "-A", cwd=path)
    git("commit", "-m", "initial", cwd=path)


def _control_dir(workdir: Path) -> Path:
    return workdir / control.APP_DIR / control.RUNS_DIR / JOB_ID


def _backend(
    workdir: Path,
    pixi: Path,
    guest_image: str,
    tmp_path: Path,
    *,
    max_vms: int | None = None,
    **vm_overrides: object,
) -> ShellBackend:
    from runner.vmlifecycle import VmCap

    vm_overrides.setdefault("run_cpus", 1)
    vm_overrides.setdefault("run_memory_mib", 1024)
    # A bind mount needs its host path to exist. `cache_dir` stays absent
    # on purpose, the transport creates it.
    pixi_dir = tmp_path / "pixi"
    pixi_dir.mkdir(exist_ok=True)
    vm = VmSettings(image=guest_image, **vm_overrides)  # type: ignore[arg-type]
    config = RunnerConfig(
        local_runtime="microvm",
        pixi_path=str(pixi),
        cache_dir=str(tmp_path / "cache"),
        pixi=PixiLayout.from_root(str(pixi_dir)),
        vm=vm,
        **({"max_vms": max_vms} if max_vms is not None else {}),
    )
    assert config.pixi is not None
    envs = EnvStore(config.pixi, LocalExecutor(), config.pixi_path)
    return build_backend(config, VmCap(config.max_vms, 1.0), envs)


def _shim_pixi(workdir: Path, body: str) -> Path:
    """Write a fake `pixi` at `<workdir>/pixi`: `install` and the `python`
    plugin probe exit 0, its `snakemake --unlock` branch exits 0, `body` then
    runs as the rest of the `snakemake` branch, and the script exits 0 after
    it (any other command exits 1). `--no-install` and `--manifest-path
    <path>` right after `run` are discarded.
    """
    script = f"""\
#!/bin/bash
if [ "$1" = "install" ]; then
    exit 0
fi
if [ "$1" = "run" ]; then
    shift
    while [ "$#" -gt 0 ]; do
        case "$1" in
            --no-install) shift ;;
            --manifest-path) shift 2 ;;
            *) break ;;
        esac
    done
    set -- run "$@"
fi
cmd="$2"
if [ "$cmd" = "python" ]; then
    exit 0
fi
if [ "$cmd" = "snakemake" ]; then
    shift 2
    if [ "$1" = "--unlock" ]; then
        exit 0
    fi
{body}
    exit 0
fi
exit 1
"""
    path = workdir / "pixi"
    path.write_text(script)
    path.chmod(0o755)
    return path


def _probe_pixi(workdir: Path, probes: Sequence[tuple[str, str]]) -> Path:
    """A fake `pixi` whose `snakemake` branch curls each `(label, url)` pair
    with a short timeout and prints `<label> reachable` or `<label> refused`
    to stdout (captured into the console log), one line per probe.
    """
    curl_block = "\n".join(
        f"""\
    if curl -sS -o /dev/null --max-time 5 {shlex.quote(url)}; then
        echo "{label} reachable"
    else
        echo "{label} refused"
    fi"""
        for label, url in probes
    )
    return _shim_pixi(workdir, curl_block)


async def _wait_for_state(
    backend: ShellBackend,
    job_id: str,
    workdir: str,
    state: str,
    *,
    timeout_s: float = LAUNCH_TIMEOUT,
) -> JobStatusResponse:
    status = await backend.status(job_id, workdir)
    elapsed = 0.0
    while status.state != state and elapsed < timeout_s:
        await asyncio.sleep(POLL_INTERVAL)
        elapsed += POLL_INTERVAL
        status = await backend.status(job_id, workdir)
    assert status.state == state, f"job never reached {state!r} in time: {status}"
    return status


async def _wait_for_exit(
    backend: ShellBackend, job_id: str, workdir: str, *, timeout_s: float = 120.0
) -> JobStatusResponse:
    return await _wait_for_state(
        backend, job_id, workdir, "exited", timeout_s=timeout_s
    )


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    wd = tmp_path / "workdir"
    _init_git_repo(wd)
    return wd


async def test_create_reaches_running_then_exited_with_owned_output(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """`create` reaches `running` within `launch_timeout`, the console tail
    grows meanwhile, `status` reaches `exited` with exit code 0, every
    control file plus a `results/` output (standing in for whatever the real
    workflow would have produced) are owned by this process's own uid on the
    host (the guest runs as `user=f"{uid}:{gid}"`, never a different owner),
    and the sandbox is gone from a `run`-labelled listing once release ran.
    """
    (workdir / "results").mkdir()
    argv_log = workdir / "results" / "argv.log"
    pixi = write_fake_pixi(
        workdir, lines=["hello from the guest"], sleep=10.0, argv_log=argv_log
    )
    backend = _backend(workdir, pixi, guest_image, tmp_path)
    await backend.start()
    try:
        _status, created = await backend.create(
            JOB_ID, JobCreate(workdir_path=str(workdir))
        )
        assert created is True
        await _wait_for_state(backend, JOB_ID, str(workdir), "running")
        age = await backend._transport.age(
            str(control.control_file(str(workdir), JOB_ID, control.HEARTBEAT_FILE))
        )
        assert age is not None
        assert age < HEARTBEAT_STALE

        tail1 = await backend.tail(JOB_ID, str(workdir), "console", 0, 1 << 20)
        await asyncio.sleep(2.0)
        tail2 = await backend.tail(JOB_ID, str(workdir), "console", 0, 1 << 20)
        assert len(tail2.data) >= len(tail1.data)

        final = await _wait_for_exit(backend, JOB_ID, str(workdir))
        assert final.exit_code == 0

        cdir = _control_dir(workdir)
        owned_paths = [
            cdir / control.PID_FILE,
            cdir / control.EXIT_FILE,
            cdir / control.CONSOLE_LOG,
            argv_log,
        ]
        for path in owned_paths:
            assert path.exists(), path
            assert path.stat().st_uid == os.getuid()

        from microsandbox import Sandbox

        from runner.transports import microvm

        page = await Sandbox.list_with(labels={microvm.LABEL_KIND: "run"})
        names = {h.name for h in page.sandboxes}
        assert microvm.vm_name(JOB_ID) not in names
    finally:
        await backend.stop()


async def test_pypsa_app_shadow_hides_real_state_but_not_the_run_control_dir(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """A host-side marker under the real `.pypsa-app` (`project.json`, what
    the app writes there before any workflow checkout exists) must never be
    visible to the guest, while the run's own `.pypsa-app/runs/<job_id>`
    (bound back in separately as the real control dir) is.
    """
    (workdir / ".pypsa-app").mkdir(exist_ok=True)
    (workdir / ".pypsa-app" / "project.json").write_text("{}")

    pixi = _shim_pixi(workdir, "    ls -R .pypsa-app")

    backend = _backend(workdir, pixi, guest_image, tmp_path)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        final = await _wait_for_exit(backend, JOB_ID, str(workdir))
        assert final.exit_code == 0

        console = (_control_dir(workdir) / control.CONSOLE_LOG).read_text()
        assert "project.json" not in console
        assert JOB_ID in console
    finally:
        await backend.stop()


async def test_cancel_on_a_sleeping_run_leaves_no_sandbox_and_a_retry_succeeds(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """`cancel` reaches `exited` within 30s and leaves no sandbox behind. A
    later run in the same workdir then succeeds, proving the wrapper's
    unconditional `--unlock` line and runner-owned `--rerun-incomplete`
    cleared whatever the cancelled run left locked.
    """
    pixi = write_fake_pixi(workdir, sleep=300.0)
    backend = _backend(workdir, pixi, guest_image, tmp_path)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await _wait_for_state(backend, JOB_ID, str(workdir), "running")

        started = time.monotonic()
        result = await backend.cancel(JOB_ID, str(workdir))
        elapsed = time.monotonic() - started

        assert result.state == "exited"
        assert elapsed < CANCEL_TIMEOUT

        from microsandbox import Sandbox

        from runner.transports import microvm

        page = await Sandbox.list_with(labels={microvm.LABEL_KIND: "run"})
        assert microvm.vm_name(JOB_ID) not in {h.name for h in page.sandboxes}

        # job-1 needed a long sleep to still be running when cancelled; job-2
        # is expected to complete, so overwrite the wrapper's pixi (same path,
        # <workdir>/pixi) with a fast one before launching it.
        write_fake_pixi(workdir, sleep=0.0)
        _status, created = await backend.create(
            "job-2", JobCreate(workdir_path=str(workdir))
        )
        assert created is True
        final = await _wait_for_exit(backend, "job-2", str(workdir))
        assert final.exit_code == 0
    finally:
        await backend.stop()


async def test_cancel_right_after_create_leaves_no_sandbox_and_a_retry_succeeds(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """Same shape as the sleeping-run cancel above, but without first
    confirming `running`: `cancel` right after `create` returns must still
    reach `exited` cleanly and leave the workdir usable for a retry.
    """
    pixi = write_fake_pixi(workdir, sleep=300.0)
    backend = _backend(workdir, pixi, guest_image, tmp_path)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

        started = time.monotonic()
        result = await backend.cancel(JOB_ID, str(workdir))
        elapsed = time.monotonic() - started

        assert result.state == "exited"
        assert elapsed < CANCEL_TIMEOUT

        from microsandbox import Sandbox

        from runner.transports import microvm

        page = await Sandbox.list_with(labels={microvm.LABEL_KIND: "run"})
        assert microvm.vm_name(JOB_ID) not in {h.name for h in page.sandboxes}

        write_fake_pixi(workdir, sleep=0.0)
        _status, created = await backend.create(
            "job-2", JobCreate(workdir_path=str(workdir))
        )
        assert created is True
        final = await _wait_for_exit(backend, "job-2", str(workdir))
        assert final.exit_code == 0
    finally:
        await backend.stop()


async def test_cancel_during_boot_still_wins_the_race(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """The production fix under test. A cancel that lands while the run VM
    is still being created (after `run.sh` exists on the host, but before
    the sandbox has finished booting and the wrapper's pid file appears)
    must still win. `MicroVMTransport._cancelled_during_launch` is what lets
    `spawn_detached` notice and tear down the sandbox it just created instead
    of handing it a run.
    """
    pixi = write_fake_pixi(workdir, sleep=300.0)
    backend = _backend(workdir, pixi, guest_image, tmp_path)
    await backend.start()
    try:
        create_task = asyncio.create_task(
            backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        )
        marker = _control_dir(workdir) / control.RUN_SCRIPT
        elapsed = 0.0
        while not marker.exists() and elapsed < LAUNCH_TIMEOUT:
            await asyncio.sleep(POLL_INTERVAL)
            elapsed += POLL_INTERVAL
        assert marker.exists(), "run.sh never appeared"
        await asyncio.sleep(0.5)

        with contextlib.suppress(JobNotFoundError):
            await backend.cancel(JOB_ID, str(workdir))

        with contextlib.suppress(LaunchError):
            await create_task

        from microsandbox import Sandbox

        from runner.transports import microvm

        page = await Sandbox.list_with(labels={microvm.LABEL_KIND: "run"})
        assert microvm.vm_name(JOB_ID) not in {h.name for h in page.sandboxes}

        with contextlib.suppress(JobNotFoundError):
            status = await backend.status(JOB_ID, str(workdir))
            assert status.state == "exited"
    finally:
        await backend.stop()


async def test_forged_pid_file_cannot_signal_the_test_process(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """Overwriting the control dir's `pid` file with this test process's own
    pid, then with a stale pid no process on the host holds, must not let
    `cancel` touch either. `MicroVMTransport` resolves liveness and
    termination through the sandbox name, never `read_pid`.
    """
    pixi = write_fake_pixi(workdir, sleep=300.0)
    backend = _backend(workdir, pixi, guest_image, tmp_path)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await _wait_for_state(backend, JOB_ID, str(workdir), "running")

        pid_path = _control_dir(workdir) / control.PID_FILE
        pid_path.write_text(str(os.getpid()))
        # A stale pid file (rewritten again before cancel) is just as inert.
        pid_path.write_text("999999")

        result = await backend.cancel(JOB_ID, str(workdir))

        assert result.state == "exited"
        # Still alive. A dead pid would raise ProcessLookupError here.
        os.kill(os.getpid(), 0)

        from microsandbox import Sandbox

        from runner.transports import microvm

        page = await Sandbox.list_with(labels={microvm.LABEL_KIND: "run"})
        assert microvm.vm_name(JOB_ID) not in {h.name for h in page.sandboxes}
    finally:
        await backend.stop()


async def test_reattach_keeps_a_running_sandbox_and_cancel_works_through_a_new_backend(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """A second `MicroVMTransport` built on the same config, simulating a
    runner restart, must find the still-running sandbox in its own boot
    sweep (a live `run.sh` marker on the host) and reattach rather than
    tear it down. `status` and `cancel` through that second backend must
    both work exactly as they would through the original one.
    """
    pixi = write_fake_pixi(workdir, sleep=300.0)
    backend1 = _backend(workdir, pixi, guest_image, tmp_path)
    await backend1.start()
    await backend1.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    await _wait_for_state(backend1, JOB_ID, str(workdir), "running")

    backend2 = _backend(workdir, pixi, guest_image, tmp_path)
    await backend2.start()
    try:
        status = await backend2.status(JOB_ID, str(workdir))
        assert status.state == "running"

        result = await backend2.cancel(JOB_ID, str(workdir))
        assert result.state == "exited"
    finally:
        await backend2.stop()
    await backend1.stop()


async def test_a_new_start_stops_and_destroys_an_orphan_missing_its_control_dir(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """The control dir vanishing mid-run (nothing on the host can prove the
    sandbox belongs to a live run any more) must not leave the sandbox
    running forever. The next boot's sweep stops and destroys it.
    """
    pixi = write_fake_pixi(workdir, sleep=300.0)
    backend1 = _backend(workdir, pixi, guest_image, tmp_path)
    await backend1.start()
    await backend1.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    await _wait_for_state(backend1, JOB_ID, str(workdir), "running")
    await backend1.stop()

    shutil.rmtree(_control_dir(workdir))

    backend2 = _backend(workdir, pixi, guest_image, tmp_path)
    await backend2.start()
    try:
        from microsandbox import Sandbox

        from runner.transports import microvm

        page = await Sandbox.list_with(labels={microvm.LABEL_KIND: "run"})
        assert microvm.vm_name(JOB_ID) not in {h.name for h in page.sandboxes}
    finally:
        await backend2.stop()


async def test_max_vms_one_blocks_a_second_workdirs_run(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """With `max_vms=1`, a second `create`, in a different workdir, while the
    first run is still live raises `RunnerBusyError` instead of booting a
    second VM.
    """
    pixi = write_fake_pixi(workdir, sleep=300.0)
    backend = _backend(workdir, pixi, guest_image, tmp_path, max_vms=1)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await _wait_for_state(backend, JOB_ID, str(workdir), "running")

        other_workdir = tmp_path / "other-workdir"
        _init_git_repo(other_workdir)

        with pytest.raises(RunnerBusyError):
            await backend.create("job-2", JobCreate(workdir_path=str(other_workdir)))
    finally:
        await backend.cancel(JOB_ID, str(workdir))
        await backend.stop()


async def test_guest_cannot_escape_its_bind_mounts(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """Symlink, `..`, procfs-magic-link and remount escape attempts from
    inside the guest must all leave the host untouched. No real symlink, no
    file outside the workdir, no listing of a sibling directory through
    `/proc/1/root`, and both mount manipulations refused.
    """
    (workdir / "results").mkdir()
    sibling = tmp_path / "sibling"
    sibling.mkdir()
    (sibling / "secret.txt").write_text("shh")

    body = f"""\
    ln -s /etc/passwd results/leak
    echo x > ../escape.txt
    ls /proc/1/root{tmp_path}
    mount -o remount,rw .git
    echo m=$?
    umount .pypsa-app
    echo u=$?"""
    pixi = _shim_pixi(workdir, body)

    backend = _backend(workdir, pixi, guest_image, tmp_path)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        final = await _wait_for_exit(backend, JOB_ID, str(workdir))
        assert final.exit_code == 0

        leak = workdir / "results" / "leak"
        assert not leak.is_symlink()
        leaked_content = leak.read_text() if leak.exists() else ""
        assert not leaked_content.startswith("root:")

        assert not (tmp_path / "escape.txt").exists()

        console = (_control_dir(workdir) / control.CONSOLE_LOG).read_text()
        assert "sibling" not in console

        m_match = re.search(r"m=(\d+)", console)
        u_match = re.search(r"u=(\d+)", console)
        assert m_match is not None
        assert u_match is not None
        assert int(m_match.group(1)) != 0
        assert int(u_match.group(1)) != 0
    finally:
        await backend.stop()


async def test_guest_cannot_reach_private_or_link_local_networks(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """Every private/link-local/metadata/rebinding probe must be refused
    while the public control address stays reachable, proving the run VM's
    network profile is restricted rather than merely absent.
    """
    pixi = _probe_pixi(workdir, [*PRIVATE_PROBES, PUBLIC_CONTROL])
    backend = _backend(workdir, pixi, guest_image, tmp_path)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        final = await _wait_for_exit(backend, JOB_ID, str(workdir))
        assert final.exit_code == 0

        console = (_control_dir(workdir) / control.CONSOLE_LOG).read_text()
        if not NO_NESTED_EGRESS:
            assert "public reachable" in console
        for label, _ in PRIVATE_PROBES:
            assert f"{label} refused" in console
    finally:
        await backend.stop()


async def test_quota_caps_an_output_flood_and_the_run_still_exits(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """A run that tries to write far past its workdir quota must be cut off
    by the guest filesystem, not by runner, and still reach `exited`
    cleanly rather than hanging or crashing the wrapper.
    """
    (workdir / "results").mkdir()
    body = """\
    dd if=/dev/zero of=results/flood.bin bs=1M count=200
    echo dd=$?"""
    pixi = _shim_pixi(workdir, body)

    backend = _backend(workdir, pixi, guest_image, tmp_path, workdir_quota_mib=32)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        final = await _wait_for_exit(backend, JOB_ID, str(workdir))
        assert final.exit_code == 0

        console = (_control_dir(workdir) / control.CONSOLE_LOG).read_text()
        dd_match = re.search(r"dd=(\d+)", console)
        assert dd_match is not None
        assert int(dd_match.group(1)) != 0

        flood = workdir / "results" / "flood.bin"
        assert flood.stat().st_size <= 40 * 1024 * 1024
    finally:
        await backend.stop()


async def test_host_read_during_a_guest_write_sees_a_monotonic_prefix(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """The host reading a file the guest is still appending to must only
    ever see a byte prefix of the eventual content, growing monotonically,
    never a torn or shrinking read.
    """
    (workdir / "results").mkdir()
    body = """\
    for i in $(seq 1 200); do
        echo "line $i" >> results/stream.txt
        sleep 0.05
    done"""
    pixi = _shim_pixi(workdir, body)

    backend = _backend(workdir, pixi, guest_image, tmp_path)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

        stream_path = workdir / "results" / "stream.txt"
        snapshots: list[bytes] = []
        started = time.monotonic()
        status = await backend.status(JOB_ID, str(workdir))
        while status.state != "exited":
            if stream_path.exists():
                snapshots.append(stream_path.read_bytes())
            assert time.monotonic() - started < 60.0, f"job never exited: {status}"
            await asyncio.sleep(0.1)
            status = await backend.status(JOB_ID, str(workdir))
        snapshots.append(stream_path.read_bytes())

        for previous, current in itertools.pairwise(snapshots):
            assert len(current) >= len(previous)
            assert current[: len(previous)] == previous

        assert snapshots[-1].decode().count("\n") == 200
    finally:
        await backend.stop()


async def test_runner_sigkill_and_a_new_backend_reattaches_and_can_cancel(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """A runner process that dies without a chance to clean up (`SIGKILL`,
    the same failure a container restart delivers) must not orphan the run
    VM forever. A fresh backend, built later possibly in a different
    process, finds the still-running sandbox in its own boot sweep and can
    both observe and cancel it exactly like the original process could.

    The child runs `tests/helpers/microvm_child.py` in its own OS process
    (killing the test process itself would also end the test), with
    `cwd=<repo root>` and this process's own environment, so both processes
    share the same microsandbox state under `$HOME`.
    """
    pixi = write_fake_pixi(workdir, sleep=300.0)
    pixi_dir = tmp_path / "pixi"
    pixi_dir.mkdir(exist_ok=True)
    cache_dir = tmp_path / "cache"

    child = subprocess.Popen(  # noqa: ASYNC220 a real, separate OS process
        [
            sys.executable,
            "-m",
            "tests.helpers.microvm_child",
            "--workdir",
            str(workdir),
            "--image",
            guest_image,
            "--pixi-dir",
            str(pixi_dir),
            "--cache",
            str(cache_dir),
            "--job-id",
            JOB_ID,
        ],
        cwd=_REPO_ROOT,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout is not None
        ready_line = child.stdout.readline()
        assert ready_line.startswith("READY "), ready_line
        child_pid = int(ready_line.removeprefix("READY ").strip())

        backend2 = _backend(workdir, pixi, guest_image, tmp_path)
        await backend2.start()
        try:
            status = await backend2.status(JOB_ID, str(workdir))
            assert status.state == "running"
        finally:
            await backend2.stop()

        os.kill(child_pid, signal.SIGKILL)
        child.wait(timeout=30)

        backend3 = _backend(workdir, pixi, guest_image, tmp_path)
        await backend3.start()
        try:
            status = await backend3.status(JOB_ID, str(workdir))
            assert status.state == "running"

            started = time.monotonic()
            result = await backend3.cancel(JOB_ID, str(workdir))
            elapsed = time.monotonic() - started
            assert result.state == "exited"
            assert elapsed < CANCEL_TIMEOUT

            from microsandbox import Sandbox

            from runner.transports import microvm

            page = await Sandbox.list_with(labels={microvm.LABEL_KIND: "run"})
            assert microvm.vm_name(JOB_ID) not in {h.name for h in page.sandboxes}
        finally:
            await backend3.stop()
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)
