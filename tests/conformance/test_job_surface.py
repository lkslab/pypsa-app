"""One assertion set over runner's `JobSurface` protocol, across the transports.

`local` is a `ShellBackend` over a real `ProcessTransport` and a fake `pixi`,
`fake` the same over `FakeTransport(live_on_spawn=True)`, `slurm` the shimmed
slurm-ssh transport (needs rsync).
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from typing import TYPE_CHECKING

import pytest

from runner import control
from runner.backend import ShellBackend
from runner.config import RunnerConfig
from runner.errors import JobNotFoundError, NoLockfileError, WorkdirBusyError
from runner.models import JobCreate
from runner.transports.process import ProcessTransport
from runner.transports.slurm_envs import RemoteEnvStore
from tests.support.fakes.transport import FakeTransport
from tests.support.git import git
from tests.support.pixi import write_fake_pixi
from tests.support.runner import (
    build_slurm_transport,
    wait_for_exit,
    wait_for_state,
)

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from runner.protocols import JobSurface
    from runner.transport import Transport

JOB_ID = "job-1"
OTHER_ID = "job-2"
TIMEOUT = 30.0
LINES = ["line one", "line two"]


@dataclass
class Rig:
    """A backend plus what the shared cases need to steer and inspect it."""

    backend: JobSurface
    transport: Transport
    workdir: str
    kind: str

    async def finish(self) -> None:
        """Let a run that would otherwise run on reach `exited`."""
        if self.kind == "fake":
            assert isinstance(self.transport, FakeTransport)
            self._fake_exit()
        else:
            await wait_for_exit(self.backend, JOB_ID, self.workdir, timeout=TIMEOUT)

    def _fake_exit(self) -> None:
        assert isinstance(self.transport, FakeTransport)
        for name, data in (
            (control.EXIT_FILE, b"0"),
            (control.CONSOLE_LOG, "\n".join(LINES).encode() + b"\n"),
        ):
            self.transport.files[self._path(name)] = data
        self.transport.alive_jobs.discard(JOB_ID)

    def _path(self, name: str, job_id: str = JOB_ID) -> str:
        return str(control.control_file(self.workdir, job_id, name))

    async def has_control_dir(self) -> bool:
        return (
            await self.transport.file_size(self._path(control.RUN_SCRIPT)) is not None
        )

    async def is_alive(self) -> bool:
        return await self.transport.is_alive(JOB_ID, self.workdir)


@pytest.fixture(
    params=[
        "local",
        "fake",
        pytest.param(
            "slurm",
            marks=pytest.mark.skipif(
                shutil.which("rsync") is None, reason="rsync is not installed"
            ),
        ),
    ]
)
def kind(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    wd = tmp_path / "workdir"
    wd.mkdir()
    git("init", cwd=wd)
    # The slurm transport installs its env from the lock, so every run needs one.
    (wd / "pixi.lock").write_text("version: 6\n")
    (wd / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    git("add", "-A", cwd=wd)
    git("commit", "-m", "initial", cwd=wd)
    return wd


@pytest.fixture
def make_rig(
    kind: str,
    workdir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., Rig]:
    def _make(**pixi_kwargs: object) -> Rig:
        config = RunnerConfig(local_runtime="unsafe-process", launch_timeout=5.0)
        transport: Transport
        if kind == "fake":
            transport = FakeTransport(live_on_spawn=True)
            backend = ShellBackend(transport, config)
        elif kind == "slurm":
            pixi_dir = tmp_path / "remote" / ".pixi" / "bin"
            pixi_dir.mkdir(parents=True)
            write_fake_pixi(pixi_dir, lines=LINES, **pixi_kwargs)  # type: ignore[arg-type]
            slurm, spec = build_slurm_transport(tmp_path, monkeypatch)
            from pypsa_app.backend.services.runs.compute.adapter import (
                slurm_runner_config,
            )

            transport = slurm
            backend = ShellBackend(
                slurm, slurm_runner_config(spec), envs=RemoteEnvStore(slurm)
            )
        else:
            pixi_dir = tmp_path / "pixi_home"
            pixi_dir.mkdir()
            pixi = write_fake_pixi(pixi_dir, lines=LINES, **pixi_kwargs)  # type: ignore[arg-type]
            config = RunnerConfig(
                local_runtime="unsafe-process",
                pixi_path=str(pixi),
                launch_timeout=5.0,
            )
            transport = ProcessTransport(10.0)
            backend = ShellBackend(transport, config)
        return Rig(backend, transport, str(workdir), kind)

    return _make


def _spec(rig: Rig) -> JobCreate:
    return JobCreate(workdir_path=rig.workdir)


async def test_create_queues_then_status_walks_to_running_then_exited(
    make_rig: Callable[..., Rig],
) -> None:
    rig = make_rig(sleep=1.5)

    status, created = await rig.backend.create(JOB_ID, _spec(rig))
    assert created is True
    assert status.state in {"queued", "running"}
    running = await wait_for_state(
        rig.backend, JOB_ID, rig.workdir, "running", timeout=TIMEOUT
    )
    assert running.exit_code is None
    await rig.finish()

    final = await rig.backend.status(JOB_ID, rig.workdir)
    assert (final.state, final.exit_code) == ("exited", 0)


async def test_second_create_while_running_raises_workdir_busy(
    make_rig: Callable[..., Rig],
) -> None:
    rig = make_rig(sleep=30)
    await rig.backend.create(JOB_ID, _spec(rig))
    await wait_for_state(rig.backend, JOB_ID, rig.workdir, "running", timeout=TIMEOUT)

    with pytest.raises(WorkdirBusyError):
        await rig.backend.create(OTHER_ID, _spec(rig))

    await rig.backend.cancel(JOB_ID, rig.workdir)


async def test_tail_returns_console_text_and_exited(
    make_rig: Callable[..., Rig],
) -> None:
    rig = make_rig(sleep=0.2)
    await rig.backend.create(JOB_ID, _spec(rig))
    await rig.finish()

    tail = await rig.backend.tail(JOB_ID, rig.workdir, "console", 0, 10_000)

    assert tail.exited is True
    assert all(line in tail.data for line in LINES)


async def test_cancel_ends_exited_with_no_live_process(
    make_rig: Callable[..., Rig],
) -> None:
    rig = make_rig(sleep=30)
    await rig.backend.create(JOB_ID, _spec(rig))
    await wait_for_state(rig.backend, JOB_ID, rig.workdir, "running", timeout=TIMEOUT)

    result = await rig.backend.cancel(JOB_ID, rig.workdir)

    assert result.state == "exited"
    assert not await rig.is_alive()


async def test_cancel_after_exit_is_a_no_op(make_rig: Callable[..., Rig]) -> None:
    rig = make_rig(sleep=0.2)
    await rig.backend.create(JOB_ID, _spec(rig))
    await rig.finish()
    before = await rig.backend.status(JOB_ID, rig.workdir)

    after = await rig.backend.cancel(JOB_ID, rig.workdir)

    assert after == before
    assert after.state == "exited"


async def test_delete_removes_the_control_dir(make_rig: Callable[..., Rig]) -> None:
    rig = make_rig(sleep=0.2)
    await rig.backend.create(JOB_ID, _spec(rig))
    await rig.finish()
    assert await rig.has_control_dir()

    await rig.backend.delete(JOB_ID, rig.workdir)

    assert not await rig.has_control_dir()
    with pytest.raises(JobNotFoundError):
        await rig.backend.status(JOB_ID, rig.workdir)


async def test_status_of_an_unknown_job_raises_not_found(
    make_rig: Callable[..., Rig],
) -> None:
    rig = make_rig()

    with pytest.raises(JobNotFoundError):
        await rig.backend.status("nope", rig.workdir)


async def test_health_reports_the_transport(make_rig: Callable[..., Rig]) -> None:
    rig = make_rig()

    health = await rig.backend.health()

    assert health.transport is True
    assert health.status == "ok"


async def test_ensure_env_without_a_lockfile(
    make_rig: Callable[..., Rig], workdir: Path, kind: str
) -> None:
    """No env store returns None, the slurm transport is its own store and refuses."""
    rig = make_rig()
    (workdir / "pixi.lock").unlink()

    if kind == "slurm":
        with pytest.raises(NoLockfileError):
            await rig.backend.ensure_env(rig.workdir)
    else:
        assert await rig.backend.ensure_env(rig.workdir) is None
