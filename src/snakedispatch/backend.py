"""`ShellBackend`, the launcher's whole orchestration, over a `Transport`.

Every method reconstructs its answer from the run's control directory (the
path contract in `control.py`) at call time, there is no in-memory job
record, no background loop, no cache. `build_backend` is the one place a
`LauncherConfig` becomes a live `Transport`.
"""

from __future__ import annotations

import asyncio
import json
import signal
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from snakedispatch import control
from snakedispatch.models import HealthResponse, JobStatusResponse, TailResponse
from snakedispatch.plugin import DEPLOYED_PLUGIN_PATH, plugin_source
from snakedispatch.transports.process import ProcessTransport
from snakedispatch.wrapper import build_wrapper_script

if TYPE_CHECKING:
    from snakedispatch.config import LauncherConfig
    from snakedispatch.control import Stream
    from snakedispatch.models import JobCreate, JobState
    from snakedispatch.transport import Transport

# Cancel escalates SIGTERM -> SIGKILL after this long without the process
# group going quiet.
_CANCEL_TIMEOUT = 5.0
_POLL_INTERVAL = 0.5
_MAX_TAIL_LIMIT = 1 << 20  # 1 MiB


class JobNotFoundError(LookupError):
    """No control directory exists for this job id in this workdir."""


class LaunchError(RuntimeError):
    """A run failed to launch, not a git checkout, or the pid file never appeared."""


class LocalRunsDisabledError(RuntimeError):
    """`transport` is `process` but `local_runtime` is `disabled`.

    Runs are refused outright rather than launched unsandboxed.
    """


class ShellBackend:
    """Create, inspect and tear down runs over one `Transport`.

    Every call takes the run's `workdir` explicitly, never stored. The
    caller, the app, owns project/workdir bookkeeping, and is the only
    place that association lives.
    """

    def __init__(self, transport: Transport, config: LauncherConfig) -> None:
        self._transport = transport
        self._config = config

    async def _read_text(self, path: str) -> str | None:
        """Read the whole of a small control file, or `None` if it is missing."""
        size = await self._transport.file_size(path)
        if size is None:
            return None
        data = await self._transport.read_range(path, 0, size)
        return data.decode("utf-8", errors="replace")

    def _marker(self, workdir: str, job_id: str) -> str:
        """`run.sh`'s path, written last among `create`'s files, so its
        presence is this backend's proof that a job with this id exists.
        """
        return str(control.control_file(workdir, job_id, control.RUN_SCRIPT))

    async def create(
        self, job_id: str, spec: JobCreate
    ) -> tuple[JobStatusResponse, bool]:
        """Launch a new run, or hand back the existing one for the same id.

        Idempotent on `job_id`. A control directory that already exists is
        never touched again, so a retried request is safe.
        """
        if (
            self._config.transport == "process"
            and self._config.local_runtime == "disabled"
        ):
            msg = "Local runs are disabled on this launcher"
            raise LocalRunsDisabledError(msg)

        workdir = spec.workdir_path
        marker = self._marker(workdir, job_id)
        if await self._transport.file_size(marker) is not None:
            return await self.status(job_id, workdir), False

        probe = await self._transport.run(
            "git rev-parse --is-inside-work-tree", cwd=workdir
        )
        if probe.exit_status != 0:
            msg = f"workdir is not a git checkout: {workdir}"
            raise LaunchError(msg)

        sha_result = await self._transport.run("git rev-parse HEAD", cwd=workdir)
        status_result = await self._transport.run("git status --porcelain", cwd=workdir)
        if sha_result.exit_status != 0 or status_result.exit_status != 0:
            msg = f"git probe failed in workdir: {workdir}"
            raise LaunchError(msg)
        git_sha = sha_result.stdout.strip()
        git_dirty = any(line.strip() for line in status_result.stdout.splitlines())

        await self._transport.write_file(
            str(control.control_file(workdir, job_id, control.GIT_FILE)),
            json.dumps({"sha": git_sha, "dirty": git_dirty}),
        )

        for rel_path, content in (spec.extra_files or {}).items():
            target = str(PurePosixPath(workdir) / rel_path)
            await self._transport.write_file(target, content)

        plugin_path = str(
            control.control_file(
                workdir, job_id, f"{control.PLUGIN_DIR}/{DEPLOYED_PLUGIN_PATH}"
            )
        )
        await self._transport.write_file(plugin_path, plugin_source())

        control_dir = str(control.control_dir(workdir, job_id))
        script = build_wrapper_script(
            pixi_path=self._config.pixi_path,
            control_dir=control_dir,
            configfile=spec.configfile,
            snakemake_args=[
                *self._config.default_snakemake_args,
                *(spec.snakemake_args or []),
            ],
            job_id=job_id,
            cache_dir=self._config.cache_dir,
        )
        await self._transport.write_file(marker, script, executable=True)

        await self._transport.spawn_detached(marker, cwd=workdir)

        pid_path = str(control.control_file(workdir, job_id, control.PID_FILE))
        elapsed = 0.0
        pid_found = await self._transport.file_size(pid_path) is not None
        while not pid_found and elapsed < self._config.launch_timeout:
            await asyncio.sleep(_POLL_INTERVAL)
            elapsed += _POLL_INTERVAL
            pid_found = await self._transport.file_size(pid_path) is not None
        if not pid_found:
            msg = f"pid file never appeared for job {job_id} in {workdir}"
            raise LaunchError(msg)

        return await self.status(job_id, workdir), True

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        """This run's current state, derived fresh from its control directory."""
        if await self._transport.file_size(self._marker(workdir, job_id)) is None:
            raise JobNotFoundError(job_id)

        exit_path = str(control.control_file(workdir, job_id, control.EXIT_FILE))
        exit_text = await self._read_text(exit_path)

        state: JobState
        exit_code: int | None = None
        if exit_text is not None and exit_text.strip():
            state = "exited"
            exit_code = int(exit_text.strip())
        else:
            pid_path = str(control.control_file(workdir, job_id, control.PID_FILE))
            pid_text = await self._read_text(pid_path)
            if pid_text is not None and pid_text.strip():
                pid = int(pid_text.strip())
                alive = await self._transport.kill_group(pid, 0)
                if not alive:
                    # The wrapper may have written the exit file and exited
                    # between the read above and this liveness probe; give
                    # it one more look before reporting a bare `exited` with
                    # no exit code (which callers treat as a crash).
                    exit_text = await self._read_text(exit_path)
                    if exit_text is not None and exit_text.strip():
                        exit_code = int(exit_text.strip())
                state = "running" if alive else "exited"
            else:
                state = "queued"

        git_sha: str | None = None
        git_dirty: bool | None = None
        git_text = await self._read_text(
            str(control.control_file(workdir, job_id, control.GIT_FILE))
        )
        if git_text is not None:
            git_data = json.loads(git_text)
            git_sha = git_data.get("sha")
            git_dirty = git_data.get("dirty")

        return JobStatusResponse(
            job_id=job_id,
            state=state,
            exit_code=exit_code,
            git_sha=git_sha,
            git_dirty=git_dirty,
        )

    async def tail(
        self, job_id: str, workdir: str, stream: Stream, offset: int, limit: int
    ) -> TailResponse:
        """One chunk of `stream`, cut at the last newline unless the job has exited."""
        capped_limit = max(0, min(limit, _MAX_TAIL_LIMIT))
        current = await self.status(job_id, workdir)
        exited = current.state == "exited"

        path = str(control.control_file(workdir, job_id, control.STREAM_FILES[stream]))
        raw = await self._transport.read_range(path, offset, capped_limit)

        if exited:
            kept = raw
        else:
            newline_at = raw.rfind(b"\n")
            kept = b"" if newline_at == -1 else raw[: newline_at + 1]

        return TailResponse(
            stream=stream,
            offset=offset,
            next_offset=offset + len(kept),
            data=kept.decode("utf-8", errors="replace"),
            exited=exited,
        )

    async def _read_pid(self, workdir: str, job_id: str) -> int | None:
        pid_path = str(control.control_file(workdir, job_id, control.PID_FILE))
        pid_text = await self._read_text(pid_path)
        if pid_text is None or not pid_text.strip():
            return None
        return int(pid_text.strip())

    async def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        """Terminate the run's process group, escalating to SIGKILL if needed.

        A no-op, returning the current status, when the job already exited.
        """
        current = await self.status(job_id, workdir)
        if current.state == "exited":
            return current

        pid = await self._read_pid(workdir, job_id)
        if pid is not None:
            await self._transport.kill_group(pid, signal.SIGTERM)
            elapsed = 0.0
            alive = True
            while elapsed < _CANCEL_TIMEOUT:
                await asyncio.sleep(_POLL_INTERVAL)
                elapsed += _POLL_INTERVAL
                alive = await self._transport.kill_group(pid, 0)
                if not alive:
                    break
            if alive:
                await self._transport.kill_group(pid, signal.SIGKILL)

        await self._transport.cancel_scheduler_jobs(workdir)
        return await self.status(job_id, workdir)

    async def delete(self, job_id: str, workdir: str) -> None:
        """Cancel if still live, then remove the control directory. Nothing
        else in `workdir` is ever touched.
        """
        current = await self.status(job_id, workdir)
        if current.state != "exited":
            await self.cancel(job_id, workdir)
        await self._transport.remove_tree(str(control.control_dir(workdir, job_id)))

    async def health(self) -> HealthResponse:
        """This launcher's transport reachability plus its configured runtime.

        `image_digest` and `kvm_available` are always `None` in this phase.
        """
        transport_ok = await self._transport.probe()
        return HealthResponse(
            status="ok" if transport_ok else "degraded",
            transport=transport_ok,
            runtime=self._config.local_runtime,
        )


def build_backend(config: LauncherConfig) -> ShellBackend:
    """Build the `ShellBackend` for `config.transport`."""
    transport: Transport
    if config.transport == "process":
        transport = ProcessTransport()
    else:
        # Deferred, transports.ssh (and the asyncssh it needs) is imported
        # only once the ssh transport is actually selected.
        from snakedispatch.transport import SSHConfig  # noqa: PLC0415
        from snakedispatch.transports import ssh_transport  # noqa: PLC0415

        if config.ssh is None:
            # Unreachable, LauncherConfig's model validator requires ssh
            # settings whenever transport == "ssh".
            msg = "ssh transport selected without ssh settings"
            raise LaunchError(msg)
        transport = ssh_transport(SSHConfig(**config.ssh.model_dump()))
    return ShellBackend(transport, config)
