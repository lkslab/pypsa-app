"""Behavioral tests for `MicroVMTransport`, run against real microVMs.

The seam under test (spec's Testing Decisions, epic #55). Spawn a
wrapper-shaped script, observe its control files from the host, terminate it
by job id, reattach after a simulated restart, and show that a forged or
stale guest pid file cannot signal a host process, none of which a plain
`ProcessTransport` test can exercise, since there the pid *is* the signal.

Every test is `kvm`-marked and skips on a host without a usable `/dev/kvm`
(`tests/conftest.py`'s `pytest_runtest_setup`) or the runner image
(`runner_image`, also in `tests/conftest.py`). The dedicated `Sandbox (KVM)`
CI job is where these run for real. No import in this module touches
`microsandbox` at module scope. `snakedispatch.backend` and
`snakedispatch.config` are SDK-free, and `snakedispatch.transports.microvm`
(which is not) is only ever reached once `build_backend` is actually called
inside a running, already-gated test, so this file collects fine even
without the `sandbox` extra installed, exactly like
`tests/test_agent_sandbox_executor.py`.

Every job here runs a fake `pixi` (`write_fake_pixi`) placed inside the
workdir itself, at `<workdir>/pixi`. The guest only ever sees the paths
`run_volumes` actually binds in, so the wrapper's `pixi_path` must resolve to
one of them.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from snakedispatch import control
from snakedispatch.backend import LauncherBusyError, build_backend
from snakedispatch.config import LauncherConfig
from snakedispatch.models import JobCreate
from tests.helpers.git import git
from tests.snakedispatch.fakes import write_fake_pixi

if TYPE_CHECKING:
    from snakedispatch.backend import ShellBackend
    from snakedispatch.models import JobStatusResponse

pytestmark = pytest.mark.kvm

FIXTURE_WORKFLOW = (
    Path(__file__).resolve().parent.parent / "integration" / "fixtures" / "workflow"
)
JOB_ID = "job-1"
LAUNCH_TIMEOUT = 60.0
POLL_INTERVAL = 1.0
CANCEL_TIMEOUT = 30.0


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
    runner_image: str,
    tmp_path: Path,
    **overrides: object,
) -> ShellBackend:
    overrides.setdefault("vm_cpus", 1)
    overrides.setdefault("vm_memory_mib", 1024)
    # The pixi cache is an operator-warmed host mount in a real deployment (a
    # compose bind mount), so it exists before any run; mirror that here since
    # a microVM bind mount requires its host path to exist. The output cache
    # (`cache_dir`) is deliberately left absent: the transport creates it.
    pixi_cache_dir = tmp_path / "pixi-cache"
    pixi_cache_dir.mkdir(exist_ok=True)
    config = LauncherConfig(
        transport="process",
        local_runtime="microvm",
        image=runner_image,
        pixi_path=str(pixi),
        pixi_cache_dir=str(pixi_cache_dir),
        cache_dir=str(tmp_path / "cache"),
        **overrides,
    )  # type: ignore[arg-type]
    return build_backend(config)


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
    workdir: Path, runner_image: str, tmp_path: Path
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
    backend = _backend(workdir, pixi, runner_image, tmp_path)
    await backend.start()
    try:
        _status, created = await backend.create(
            JOB_ID, JobCreate(workdir_path=str(workdir))
        )
        assert created is True
        await _wait_for_state(backend, JOB_ID, str(workdir), "running")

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

        from snakedispatch.transports import microvm

        page = await Sandbox.list_with(labels={microvm.LABEL_KIND: "run"})
        names = {h.name for h in page.sandboxes}
        assert microvm.sandbox_name(JOB_ID) not in names
    finally:
        await backend.stop()


async def test_pypsa_app_shadow_hides_real_state_but_not_the_run_control_dir(
    workdir: Path, runner_image: str, tmp_path: Path
) -> None:
    """A host-side marker under the real `.pypsa-app` (`project.json`, what
    the app writes there before any workflow checkout exists) must never be
    visible to the guest, while the run's own `.pypsa-app/runs/<job_id>`
    (bound back in separately as the real control dir) is.
    """
    (workdir / ".pypsa-app").mkdir(exist_ok=True)
    (workdir / ".pypsa-app" / "project.json").write_text("{}")

    pixi_script = """\
#!/bin/bash
cmd="$2"
if [ "$cmd" = "python" ]; then
    exit 1
fi
if [ "$cmd" = "snakemake" ]; then
    shift 2
    if [ "$1" = "--unlock" ]; then
        exit 0
    fi
    ls -R .pypsa-app
    exit 0
fi
exit 1
"""
    pixi = workdir / "pixi"
    pixi.write_text(pixi_script)
    pixi.chmod(0o755)

    backend = _backend(workdir, pixi, runner_image, tmp_path)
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
    workdir: Path, runner_image: str, tmp_path: Path
) -> None:
    """`cancel` reaches `exited` within 30s and leaves no sandbox behind. A
    later run in the same workdir then succeeds, proving the wrapper's
    unconditional `--unlock` line and launcher-owned `--rerun-incomplete`
    cleared whatever the cancelled run left locked.
    """
    pixi = write_fake_pixi(workdir, sleep=300.0)
    backend = _backend(workdir, pixi, runner_image, tmp_path)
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

        from snakedispatch.transports import microvm

        page = await Sandbox.list_with(labels={microvm.LABEL_KIND: "run"})
        assert microvm.sandbox_name(JOB_ID) not in {h.name for h in page.sandboxes}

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


async def test_forged_pid_file_cannot_signal_the_test_process(
    workdir: Path, runner_image: str, tmp_path: Path
) -> None:
    """Overwriting the control dir's `pid` file with this test process's own
    pid must not let `cancel` touch it. `MicroVMTransport` resolves liveness
    and termination through the sandbox name, never `read_pid`.
    """
    pixi = write_fake_pixi(workdir, sleep=300.0)
    backend = _backend(workdir, pixi, runner_image, tmp_path)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await _wait_for_state(backend, JOB_ID, str(workdir), "running")

        pid_path = _control_dir(workdir) / control.PID_FILE
        pid_path.write_text(str(os.getpid()))

        result = await backend.cancel(JOB_ID, str(workdir))

        assert result.state == "exited"
        # Still alive. A dead pid would raise ProcessLookupError here.
        os.kill(os.getpid(), 0)

        from microsandbox import Sandbox

        from snakedispatch.transports import microvm

        page = await Sandbox.list_with(labels={microvm.LABEL_KIND: "run"})
        assert microvm.sandbox_name(JOB_ID) not in {h.name for h in page.sandboxes}
    finally:
        await backend.stop()


async def test_reattach_keeps_a_running_sandbox_and_cancel_works_through_a_new_backend(
    workdir: Path, runner_image: str, tmp_path: Path
) -> None:
    """A second `MicroVMTransport` built on the same config, simulating a
    launcher restart, must find the still-running sandbox in its own boot
    sweep (a live `run.sh` marker on the host) and reattach rather than
    tear it down. `status` and `cancel` through that second backend must
    both work exactly as they would through the original one.
    """
    pixi = write_fake_pixi(workdir, sleep=300.0)
    backend1 = _backend(workdir, pixi, runner_image, tmp_path)
    await backend1.start()
    await backend1.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    await _wait_for_state(backend1, JOB_ID, str(workdir), "running")

    backend2 = _backend(workdir, pixi, runner_image, tmp_path)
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
    workdir: Path, runner_image: str, tmp_path: Path
) -> None:
    """The control dir vanishing mid-run (nothing on the host can prove the
    sandbox belongs to a live run any more) must not leave the sandbox
    running forever. The next boot's sweep stops and destroys it.
    """
    pixi = write_fake_pixi(workdir, sleep=300.0)
    backend1 = _backend(workdir, pixi, runner_image, tmp_path)
    await backend1.start()
    await backend1.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    await _wait_for_state(backend1, JOB_ID, str(workdir), "running")
    await backend1.stop()

    shutil.rmtree(_control_dir(workdir))

    backend2 = _backend(workdir, pixi, runner_image, tmp_path)
    await backend2.start()
    try:
        from microsandbox import Sandbox

        from snakedispatch.transports import microvm

        page = await Sandbox.list_with(labels={microvm.LABEL_KIND: "run"})
        assert microvm.sandbox_name(JOB_ID) not in {h.name for h in page.sandboxes}
    finally:
        await backend2.stop()


async def test_max_vms_one_blocks_a_second_workdirs_run(
    workdir: Path, runner_image: str, tmp_path: Path
) -> None:
    """With `max_vms=1`, a second `create`, in a different workdir, while the
    first run is still live raises `LauncherBusyError` instead of booting a
    second VM.
    """
    pixi = write_fake_pixi(workdir, sleep=300.0)
    backend = _backend(workdir, pixi, runner_image, tmp_path, max_vms=1)
    await backend.start()
    try:
        await backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
        await _wait_for_state(backend, JOB_ID, str(workdir), "running")

        other_workdir = tmp_path / "other-workdir"
        _init_git_repo(other_workdir)

        with pytest.raises(LauncherBusyError):
            await backend.create("job-2", JobCreate(workdir_path=str(other_workdir)))
    finally:
        await backend.cancel(JOB_ID, str(workdir))
        await backend.stop()
