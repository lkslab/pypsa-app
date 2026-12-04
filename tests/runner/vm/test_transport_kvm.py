"""Behavioral tests for `MicroVMTransport` over a `VmHost`, against real microVMs.

They spawn a wrapper-shaped script, observe its control files from the host, terminate it by job id, reattach after a simulated restart, and show a forged or stale guest pid file cannot signal a host process. They skip without a usable `/dev/kvm` or the guest image (`tests/conftest.py`). Every job runs a fake `pixi` (`write_fake_pixi`) at `<workdir>/pixi`, a path the guest sees through `run_volumes`.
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
from microsandbox import Sandbox

from runner import control
from runner.backend import ShellBackend
from runner.calls.executor import LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.config import RunnerConfig
from runner.envstore import EnvStore
from runner.errors import JobNotFoundError, LaunchError, RunnerBusyError
from runner.exechost.settings import VmSettings
from runner.models import JobCreate
from runner.pixi import PixiLayout
from runner.runstate import HEARTBEAT_STALE
from runner.vm import MicroVMTransport, VmCap, VmHost
from runner.vm.host import LABEL_KIND
from runner.vm.transport import vm_name
from tests.support.git import git
from tests.support.pixi import write_fake_pixi
from tests.support.runner import wait_for_exit, wait_for_state
from tests.support.vm_env import NO_NESTED_EGRESS
from tests.support.waiting import async_wait_for

if TYPE_CHECKING:
    from collections.abc import Sequence

    from runner.models import JobStatusResponse, TailResponse

pytestmark = pytest.mark.kvm

_REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURE_WORKFLOW = _REPO_ROOT / "tests" / "integration" / "fixtures" / "workflow"
JOB_ID = "job-1"
LAUNCH_TIMEOUT = 60.0
EXIT_TIMEOUT = 120.0
CANCEL_TIMEOUT = 30.0

# The fixture Snakefile's `network_probe` labels minus its `stack-*` entries, `PUBLIC_CONTROL` being the one that must succeed.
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


async def _backend(
    workdir: Path,
    pixi: Path,
    guest_image: str,
    tmp_path: Path,
    *,
    max_vms: int = 1,
    **vm_overrides: object,
) -> ShellBackend:
    vm_overrides.setdefault("run_cpus", 1)
    vm_overrides.setdefault("run_memory_mib", 1024)
    # A bind needs its host path to exist, `site_tier` stays absent for the transport to create.
    pixi_dir = tmp_path / "pixi"
    pixi_dir.mkdir(exist_ok=True)
    (tmp_path / "store").mkdir(exist_ok=True)
    vm = VmSettings(
        image=guest_image,
        pixi_dir=str(pixi_dir),
        store_dir=str(tmp_path / "store"),
        **vm_overrides,  # type: ignore[arg-type]
    )
    config = RunnerConfig(
        local_runtime="microvm",
        pixi_path=str(pixi),
        site_tier=str(tmp_path / "cache"),
        pixi=PixiLayout.from_root(str(pixi_dir)),
    )
    assert config.pixi is not None
    envs = EnvStore(
        config.pixi, LocalExecutor("pixi", WorkdirLocks()), config.pixi_path
    )
    host = VmHost(vm, VmCap(max_vms, 1.0))
    await host.start()
    return ShellBackend(MicroVMTransport(config, host), config, envs)


def _shim_pixi(workdir: Path, body: str) -> Path:
    """Write a fake `pixi` at `<workdir>/pixi`, `body` running as the rest of its `snakemake` branch."""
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
    """A fake `pixi` whose `snakemake` branch curls each `(label, url)` pair and prints `<label> reachable` or `<label> refused`."""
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


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    wd = tmp_path / "workdir"
    _init_git_repo(wd)
    return wd


async def test_create_reaches_running_then_exited_with_owned_output(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """`create` reaches `running` within `launch_timeout`, `status` reaches `exited` with code 0, every output is owned by this process's uid, and release removes the sandbox."""
    (workdir / "results").mkdir()
    argv_log = workdir / "results" / "argv.log"
    pixi = write_fake_pixi(
        workdir, lines=["hello from the guest"], sleep=10.0, argv_log=argv_log
    )
    backend = await _backend(workdir, pixi, guest_image, tmp_path)
    await backend.start()
    try:
        _status, created = await backend.create(
            JOB_ID, JobCreate(workdir_path=str(workdir))
        )
        assert created is True
        await wait_for_state(
            backend, JOB_ID, str(workdir), "running", timeout=LAUNCH_TIMEOUT
        )
        age = await backend._transport.age(
            str(control.control_file(str(workdir), JOB_ID, control.HEARTBEAT_FILE))
        )
        assert age is not None
        assert age < HEARTBEAT_STALE

        tail1 = await backend.tail(JOB_ID, str(workdir), "console", 0, 1 << 20)

        async def console_line() -> TailResponse | None:
            tail = await backend.tail(JOB_ID, str(workdir), "console", 0, 1 << 20)
            return tail if "hello from the guest" in tail.data else None

        tail2 = await async_wait_for(
            console_line, timeout=LAUNCH_TIMEOUT, message="console line never landed"
        )
        assert len(tail2.data) >= len(tail1.data)

        final = await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)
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

        page = await Sandbox.list_with(labels={LABEL_KIND: "run"})
        names = {h.name for h in page.sandboxes}
        assert vm_name(JOB_ID) not in names
    finally:
        await backend.stop()


async def test_workdir_reached_through_a_symlinked_parent_still_completes(
    guest_image: str, tmp_path: Path
) -> None:
    """microsandbox refuses a bind whose source passes through a symlink, so
    the mounts send the real path while the guest keeps the caller's."""
    real_parent = tmp_path / "real-parent"
    real_parent.mkdir()
    link_parent = tmp_path / "link-parent"
    link_parent.symlink_to(real_parent)
    linked_workdir = link_parent / "workdir"
    _init_git_repo(real_parent / "workdir")
    pixi = write_fake_pixi(linked_workdir, lines=["via a symlink"], sleep=1.0)
    backend = await _backend(linked_workdir, pixi, guest_image, tmp_path)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(linked_workdir)))
        final = await wait_for_exit(
            backend, JOB_ID, str(linked_workdir), timeout=EXIT_TIMEOUT
        )
        assert final.exit_code == 0
    finally:
        await backend.stop()


async def test_pypsa_app_shadow_hides_real_state_but_not_the_run_control_dir(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """A host-side marker under the real `.pypsa-app` is invisible to the guest, while the run's own `.pypsa-app/runs/<job_id>` is visible."""
    (workdir / ".pypsa-app").mkdir(exist_ok=True)
    (workdir / ".pypsa-app" / "project.json").write_text("{}")

    pixi = _shim_pixi(workdir, "    ls -R .pypsa-app")

    backend = await _backend(workdir, pixi, guest_image, tmp_path)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        final = await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)
        assert final.exit_code == 0

        console = (_control_dir(workdir) / control.CONSOLE_LOG).read_text()
        assert "project.json" not in console
        assert JOB_ID in console
    finally:
        await backend.stop()


async def test_cancel_on_a_sleeping_run_leaves_no_sandbox_and_a_retry_succeeds(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """`cancel` reaches `exited` within 30s and leaves no sandbox, and a later run in the same workdir succeeds."""
    pixi = write_fake_pixi(workdir, sleep=300.0)
    backend = await _backend(workdir, pixi, guest_image, tmp_path)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_state(
            backend, JOB_ID, str(workdir), "running", timeout=LAUNCH_TIMEOUT
        )

        started = time.monotonic()
        result = await backend.cancel(JOB_ID, str(workdir))
        elapsed = time.monotonic() - started

        assert result.state == "exited"
        assert elapsed < CANCEL_TIMEOUT

        page = await Sandbox.list_with(labels={LABEL_KIND: "run"})
        assert vm_name(JOB_ID) not in {h.name for h in page.sandboxes}

        # job-1 slept to stay running, job-2 needs a fast pixi at the same path.
        write_fake_pixi(workdir, sleep=0.0)
        _status, created = await backend.create(
            "job-2", JobCreate(workdir_path=str(workdir))
        )
        assert created is True
        final = await wait_for_exit(
            backend, "job-2", str(workdir), timeout=EXIT_TIMEOUT
        )
        assert final.exit_code == 0
    finally:
        await backend.stop()


async def test_cancel_right_after_create_leaves_no_sandbox_and_a_retry_succeeds(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """`cancel` right after `create` returns still reaches `exited` cleanly and leaves the workdir usable."""
    pixi = write_fake_pixi(workdir, sleep=300.0)
    backend = await _backend(workdir, pixi, guest_image, tmp_path)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

        started = time.monotonic()
        result = await backend.cancel(JOB_ID, str(workdir))
        elapsed = time.monotonic() - started

        assert result.state == "exited"
        assert elapsed < CANCEL_TIMEOUT

        page = await Sandbox.list_with(labels={LABEL_KIND: "run"})
        assert vm_name(JOB_ID) not in {h.name for h in page.sandboxes}

        write_fake_pixi(workdir, sleep=0.0)
        _status, created = await backend.create(
            "job-2", JobCreate(workdir_path=str(workdir))
        )
        assert created is True
        final = await wait_for_exit(
            backend, "job-2", str(workdir), timeout=EXIT_TIMEOUT
        )
        assert final.exit_code == 0
    finally:
        await backend.stop()


async def test_cancel_during_boot_still_wins_the_race(
    workdir: Path, guest_image: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A cancel landing while the run VM is still being created must still win, via `_cancelled_during_launch`."""
    pixi = write_fake_pixi(workdir, sleep=300.0)
    backend = await _backend(workdir, pixi, guest_image, tmp_path)
    transport = backend._transport
    assert isinstance(transport, MicroVMTransport)
    # Entering `_create_vm` proves the spawn is past its stale-tombstone discard.
    booting = asyncio.Event()
    real_create_vm = transport._create_vm

    async def spy_create_vm(*args: object, **kwargs: object) -> object:
        booting.set()
        return await real_create_vm(*args, **kwargs)

    monkeypatch.setattr(transport, "_create_vm", spy_create_vm)
    await backend.start()
    try:
        create_task = asyncio.create_task(
            backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        )
        await asyncio.wait_for(booting.wait(), timeout=LAUNCH_TIMEOUT)

        with contextlib.suppress(JobNotFoundError):
            await backend.cancel(JOB_ID, str(workdir))

        with contextlib.suppress(LaunchError):
            await create_task

        page = await Sandbox.list_with(labels={LABEL_KIND: "run"})
        assert vm_name(JOB_ID) not in {h.name for h in page.sandboxes}

        with contextlib.suppress(JobNotFoundError):
            status = await backend.status(JOB_ID, str(workdir))
            assert status.state == "exited"
    finally:
        await backend.stop()


async def test_forged_pid_file_cannot_signal_the_test_process(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """A forged or stale pid in the control dir's `pid` file must not let `cancel` touch a host process, liveness resolving through the sandbox name."""
    pixi = write_fake_pixi(workdir, sleep=300.0)
    backend = await _backend(workdir, pixi, guest_image, tmp_path)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_state(
            backend, JOB_ID, str(workdir), "running", timeout=LAUNCH_TIMEOUT
        )

        pid_path = _control_dir(workdir) / control.PID_FILE
        pid_path.write_text(str(os.getpid()))
        # A stale pid file (rewritten again before cancel) is just as inert.
        pid_path.write_text("999999")

        result = await backend.cancel(JOB_ID, str(workdir))

        assert result.state == "exited"
        # Still alive. A dead pid would raise ProcessLookupError here.
        os.kill(os.getpid(), 0)

        page = await Sandbox.list_with(labels={LABEL_KIND: "run"})
        assert vm_name(JOB_ID) not in {h.name for h in page.sandboxes}
    finally:
        await backend.stop()


async def test_reattach_keeps_a_running_sandbox_and_cancel_works_through_a_new_backend(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """A second `MicroVMTransport` on the same config, simulating a restart, reattaches the running sandbox in its boot sweep and serves `status` and `cancel`."""
    pixi = write_fake_pixi(workdir, sleep=300.0)
    backend1 = await _backend(workdir, pixi, guest_image, tmp_path)
    await backend1.start()
    await backend1.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    await wait_for_state(
        backend1, JOB_ID, str(workdir), "running", timeout=LAUNCH_TIMEOUT
    )

    backend2 = await _backend(workdir, pixi, guest_image, tmp_path)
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
    """A control dir vanishing mid-run must not leave the sandbox running, the next boot's sweep destroying it."""
    pixi = write_fake_pixi(workdir, sleep=300.0)
    backend1 = await _backend(workdir, pixi, guest_image, tmp_path)
    await backend1.start()
    await backend1.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    await wait_for_state(
        backend1, JOB_ID, str(workdir), "running", timeout=LAUNCH_TIMEOUT
    )
    await backend1.stop()

    shutil.rmtree(_control_dir(workdir))

    backend2 = await _backend(workdir, pixi, guest_image, tmp_path)
    await backend2.start()
    try:
        page = await Sandbox.list_with(labels={LABEL_KIND: "run"})
        assert vm_name(JOB_ID) not in {h.name for h in page.sandboxes}
    finally:
        await backend2.stop()


async def test_max_vms_one_blocks_a_second_workdirs_run(
    workdir: Path, guest_image: str, tmp_path: Path
) -> None:
    """With `max_vms=1`, a second `create` in another workdir raises `RunnerBusyError` while the first run is live."""
    pixi = write_fake_pixi(workdir, sleep=300.0)
    backend = await _backend(workdir, pixi, guest_image, tmp_path, max_vms=1)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await wait_for_state(
            backend, JOB_ID, str(workdir), "running", timeout=LAUNCH_TIMEOUT
        )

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
    """Symlink, `..`, procfs and remount escape attempts from the guest leave the host untouched."""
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

    backend = await _backend(workdir, pixi, guest_image, tmp_path)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        final = await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)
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
    """Private, link-local, metadata and rebinding probes are refused while the public control address stays reachable."""
    pixi = _probe_pixi(workdir, [*PRIVATE_PROBES, PUBLIC_CONTROL])
    backend = await _backend(workdir, pixi, guest_image, tmp_path)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        final = await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)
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
    """A run writing far past its workdir quota is cut off by the guest filesystem and still reaches `exited`."""
    (workdir / "results").mkdir()
    body = """\
    dd if=/dev/zero of=results/flood.bin bs=1M count=200
    echo dd=$?"""
    pixi = _shim_pixi(workdir, body)

    backend = await _backend(workdir, pixi, guest_image, tmp_path, workdir_quota_mib=32)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        final = await wait_for_exit(backend, JOB_ID, str(workdir), timeout=EXIT_TIMEOUT)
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
    """The host reading a file the guest is appending to sees only a growing byte prefix of the final content."""
    (workdir / "results").mkdir()
    body = """\
    for i in $(seq 1 200); do
        echo "line $i" >> results/stream.txt
        sleep 0.05
    done"""
    pixi = _shim_pixi(workdir, body)

    backend = await _backend(workdir, pixi, guest_image, tmp_path)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

        stream_path = workdir / "results" / "stream.txt"
        snapshots: list[bytes] = []

        async def sampled_exit() -> JobStatusResponse | None:
            if stream_path.exists():
                snapshots.append(stream_path.read_bytes())
            status = await backend.status(JOB_ID, str(workdir))
            return status if status.state == "exited" else None

        await async_wait_for(sampled_exit, timeout=60.0, message="job never exited")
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
    """A runner killed without cleanup (`SIGKILL`) must not orphan the run VM, a fresh backend finding, observing and cancelling it.

    The child runs `tests/support/microvm_child.py` in its own process, since killing the test process would end the test.
    """
    pixi = write_fake_pixi(workdir, sleep=300.0)
    pixi_dir = tmp_path / "pixi"
    pixi_dir.mkdir(exist_ok=True)
    site_tier = tmp_path / "cache"

    child = subprocess.Popen(  # noqa: ASYNC220 a real, separate OS process
        [
            sys.executable,
            "-m",
            "tests.support.microvm_child",
            "--workdir",
            str(workdir),
            "--image",
            guest_image,
            "--pixi-dir",
            str(pixi_dir),
            "--cache",
            str(site_tier),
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

        backend2 = await _backend(workdir, pixi, guest_image, tmp_path)
        await backend2.start()
        try:
            status = await backend2.status(JOB_ID, str(workdir))
            assert status.state == "running"
        finally:
            await backend2.stop()

        os.kill(child_pid, signal.SIGKILL)
        child.wait(timeout=30)

        backend3 = await _backend(workdir, pixi, guest_image, tmp_path)
        await backend3.start()
        try:
            status = await backend3.status(JOB_ID, str(workdir))
            assert status.state == "running"

            started = time.monotonic()
            result = await backend3.cancel(JOB_ID, str(workdir))
            elapsed = time.monotonic() - started
            assert result.state == "exited"
            assert elapsed < CANCEL_TIMEOUT

            page = await Sandbox.list_with(labels={LABEL_KIND: "run"})
            assert vm_name(JOB_ID) not in {h.name for h in page.sandboxes}
        finally:
            await backend3.stop()
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=10)
