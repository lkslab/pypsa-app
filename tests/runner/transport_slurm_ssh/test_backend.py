"""`ShellBackend` over `SlurmSshTransport`, over the fake `ssh`/`rsync`/Slurm shims."""

from __future__ import annotations

import shutil
from typing import TYPE_CHECKING

import pytest

from runner.backend import ShellBackend
from runner.config import RunnerConfig
from runner.errors import WorkdirBusyError
from runner.models import JobCreate
from tests.runner.transport_slurm_ssh.helpers import JOB_ID, _rctl
from tests.support.pixi import write_fake_pixi
from tests.support.runner import wait_for_state

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from runner.transports.slurm_ssh import SlurmSshTransport

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)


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
    await wait_for_state(shell, JOB_ID, str(workdir), "running", timeout=20.0)

    try:
        with pytest.raises(WorkdirBusyError):
            await shell.create("job-2", JobCreate(workdir_path=str(workdir)))
    finally:
        await shell.cancel(JOB_ID, str(workdir))
