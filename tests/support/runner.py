"""Wait on a runner job surface until a job reaches a state."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from tests.support.slurm_shim import write_slurm_profile, write_slurm_shims
from tests.support.waiting import async_wait_for

if TYPE_CHECKING:
    from pathlib import Path

    import pytest

    from pypsa_app.backend.services.runs.backends_file import SlurmSshBackendSpec
    from runner.models import JobStatusResponse
    from runner.protocols import JobSurface
    from runner.transports.slurm_ssh import SlurmSshTransport


async def wait_for_state(
    backend: JobSurface,
    job_id: str,
    workdir: str,
    state: str,
    *,
    timeout: float,  # noqa: ASYNC109 poll deadline, same signature as async_wait_for
) -> JobStatusResponse:
    """Poll `backend.status` until the job is in `state`, else fail at the deadline."""
    last: list[JobStatusResponse] = []

    async def reached() -> JobStatusResponse | None:
        status = await backend.status(job_id, workdir)
        last[:] = [status]
        return status if status.state == state else None

    return await async_wait_for(
        reached,
        timeout=timeout,
        message=lambda: (
            f"job never reached {state!r} in time: {last[0] if last else None}"
        ),
    )


async def wait_for_exit(
    backend: JobSurface,
    job_id: str,
    workdir: str,
    *,
    timeout: float,  # noqa: ASYNC109 poll deadline, same signature as async_wait_for
) -> JobStatusResponse:
    """`wait_for_state` on `exited`."""
    return await wait_for_state(backend, job_id, workdir, "exited", timeout=timeout)


def build_slurm_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[SlurmSshTransport, SlurmSshBackendSpec]:
    """A `SlurmSshTransport` over shimmed `ssh`/`rsync`/slurm binaries, and its spec.

    The remote root is `tmp_path / "remote"`, so a fake `pixi` goes in
    `tmp_path / "remote" / ".pixi" / "bin"`.
    """
    from pypsa_app.backend.services.runs.backends_file import SlurmSshBackendSpec
    from pypsa_app.backend.services.runs.compute import slurm_transport

    shim_dir = write_slurm_shims(tmp_path / "shims")
    monkeypatch.setenv("PATH", f"{shim_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    write_slurm_profile(tmp_path / "xdg")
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
    )
    return slurm_transport(spec), spec
