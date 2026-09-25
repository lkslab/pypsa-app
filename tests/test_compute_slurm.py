"""`SlurmSshComputeBackend` behavior the shared contract suite (parametrized
across every `ComputeBackend`) never exercises: what `create` actually pushes
into the mirror and where it runs pixi, heartbeat-derived state including
staleness, `cancel`'s scancel call, and `delete`'s two-sided cleanup.

Runs against the fake `ssh`/`scancel`/`squeue`/`sinfo` shim
(`tests/helpers/slurm_shim.py`), never a real cluster.
"""

from __future__ import annotations

import os
import shutil
import time
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.services.runs.backends_file import SlurmSshBackendSpec
from pypsa_app.backend.services.runs.compute.slurm_ssh import (
    HEARTBEAT_STALE,
    SlurmSshComputeBackend,
)
from pypsa_app.backend.services.runs.compute.ssh import SshSession
from snakedispatch import control
from snakedispatch.models import JobCreate
from tests.helpers.git import git
from tests.helpers.slurm_shim import write_slurm_shims
from tests.snakedispatch.fakes import write_fake_pixi

if TYPE_CHECKING:
    from collections.abc import Callable

    from snakedispatch.models import JobStatusResponse

pytestmark = pytest.mark.skipif(
    shutil.which("rsync") is None, reason="rsync is not installed"
)

JOB_ID = "job-1"


def _init_git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    git("init", cwd=path)
    (path / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    git("add", "-A", cwd=path)
    git("commit", "-m", "initial", cwd=path)


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    wd = tmp_path / "workdir"
    _init_git_repo(wd)
    return wd


@pytest.fixture
def shim_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = write_slurm_shims(tmp_path / "shims")
    monkeypatch.setenv("PATH", f"{directory}:{os.environ['PATH']}")
    return directory


@pytest.fixture
def make_backend(
    shim_dir: Path, tmp_path: Path
) -> Callable[..., SlurmSshComputeBackend]:
    def _make(**pixi_kwargs: object) -> SlurmSshComputeBackend:
        pixi_dir = tmp_path / "pixi_home"
        pixi_dir.mkdir(exist_ok=True)
        pixi = write_fake_pixi(pixi_dir, **pixi_kwargs)
        key_path = tmp_path / "id_ed25519"
        known_hosts = tmp_path / "known_hosts"
        key_path.touch()
        known_hosts.touch()
        spec = SlurmSshBackendSpec(
            name="cluster",
            type="slurm-ssh",
            host="cluster",
            user="u",
            key_path=str(key_path),
            known_hosts=str(known_hosts),
            remote_root=str(tmp_path / "remote"),
            pixi_path=str(pixi),
        )
        session = SshSession(spec, tmp_path / "ssh")
        return SlurmSshComputeBackend(spec, session)

    return _make


def _wait_for_exit(
    backend: SlurmSshComputeBackend,
    job_id: str,
    workdir: str,
    *,
    timeout_s: float = 10.0,
) -> JobStatusResponse:
    status = backend.status(job_id, workdir)
    elapsed = 0.0
    while status.state != "exited" and elapsed < timeout_s:
        time.sleep(0.1)
        elapsed += 0.1
        status = backend.status(job_id, workdir)
    assert status.state == "exited", f"job never exited in time: {status}"
    return status


def test_create_pushes_the_snakefile_and_runs_pixi_in_the_mirror(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    backend = make_backend(lines=["ran-in-mirror"], sleep=0.1)

    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    final = _wait_for_exit(backend, JOB_ID, str(workdir))

    mirror = Path(backend.mirror(str(workdir)))
    assert (mirror / "Snakefile").read_text() == (workdir / "Snakefile").read_text()
    assert final.exit_code == 0
    tail = backend.tail(JOB_ID, str(workdir), "console", 0)
    assert "ran-in-mirror" in tail.data


def test_status_is_running_while_heartbeat_is_fresh_then_exited_with_code(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    backend = make_backend(sleep=2.0, exit_code=3)

    status = backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    assert status.state == "running"

    final = _wait_for_exit(backend, JOB_ID, str(workdir))
    assert final.exit_code == 3


def test_stale_heartbeat_reports_exited_with_no_code(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    backend = make_backend(sleep=30.0)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))

    mirror = Path(backend.mirror(str(workdir)))
    heartbeat = (
        mirror / control.APP_DIR / control.RUNS_DIR / JOB_ID / control.HEARTBEAT_FILE
    )
    stale_time = time.time() - HEARTBEAT_STALE - 5
    os.utime(heartbeat, (stale_time, stale_time))

    status = backend.status(JOB_ID, str(workdir))

    assert status.state == "exited"
    assert status.exit_code is None
    backend.cancel(JOB_ID, str(workdir))


def test_cancel_logs_scancel_for_ids_matching_the_mirror(
    make_backend: Callable[..., SlurmSshComputeBackend],
    workdir: Path,
    shim_dir: Path,
) -> None:
    backend = make_backend(sleep=30.0)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    mirror = backend.mirror(str(workdir))
    (shim_dir / "squeue.txt").write_text(f"12345 {mirror}\n67890 /some/other/dir\n")

    result = backend.cancel(JOB_ID, str(workdir))

    assert result.state == "exited"
    assert result.exit_code is None
    calls = (shim_dir / "calls.log").read_text()
    assert "scancel 12345" in calls
    assert "67890" not in calls


def test_delete_removes_remote_and_hub_control_dirs(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    _wait_for_exit(backend, JOB_ID, str(workdir))

    backend.delete(JOB_ID, str(workdir))

    mirror = Path(backend.mirror(str(workdir)))
    assert not (mirror / control.APP_DIR / control.RUNS_DIR / JOB_ID).exists()
    assert not (workdir / control.APP_DIR / control.RUNS_DIR / JOB_ID).exists()


def test_sync_excludes_pixi_and_pypsa_app_hub_content(
    make_backend: Callable[..., SlurmSshComputeBackend], workdir: Path
) -> None:
    (workdir / ".pixi").mkdir()
    (workdir / ".pixi" / "marker").write_text("hub-only")
    (workdir / ".pypsa-app").mkdir()
    (workdir / ".pypsa-app" / "unrelated.txt").write_text("hub-only")

    backend = make_backend(sleep=0.1)
    backend.create(JOB_ID, JobCreate(workdir_path=str(workdir)))
    _wait_for_exit(backend, JOB_ID, str(workdir))

    mirror = Path(backend.mirror(str(workdir)))
    assert not (mirror / ".pixi").exists()
    assert not (mirror / ".pypsa-app" / "unrelated.txt").exists()
    # The run's own control push (a separate, unfiltered rsync straight into
    # the mirror's control dir) still lands, proving the exclude is scoped to
    # the main worktree push and not blocking the run itself.
    assert (mirror / control.APP_DIR / control.RUNS_DIR / JOB_ID / "run.sh").exists()
