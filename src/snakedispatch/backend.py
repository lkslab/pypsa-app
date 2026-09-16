"""`ShellBackend`, the launcher's whole orchestration, over a `Transport`.

Every method reconstructs its answer from the run's control directory (the
path contract in `control.py`) at call time, there is no in-memory job
record, no background loop, no cache. `build_backend` is the one place a
`LauncherConfig` becomes a live `Transport`.
"""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from snakedispatch import control
from snakedispatch.caching import storage_prefix_path
from snakedispatch.models import HealthResponse, JobStatusResponse, TailResponse
from snakedispatch.plugin import DEPLOYED_PLUGIN_PATH, plugin_source
from snakedispatch.transports.process import ProcessTransport
from snakedispatch.vmhost import host_memory_mib
from snakedispatch.wrapper import build_wrapper_script

if TYPE_CHECKING:
    from snakedispatch.config import LauncherConfig
    from snakedispatch.control import Stream
    from snakedispatch.models import JobCreate, JobState
    from snakedispatch.transport import Transport

logger = logging.getLogger(__name__)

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


class WorkdirBusyError(RuntimeError):
    """Another job's control directory in the same workdir is still `running`.

    One workdir is one git checkout; two runs mutating it at once would
    corrupt each other's output, so `create` refuses a second one outright.
    """


class LauncherBusyError(RuntimeError):
    """Every run VM slot this launcher is configured for is already held.

    Raised by the microVM transport (a later phase) when `max_vms` sandboxes
    are already live; `routes.py` maps it to 503 so the app's own retry on
    `TRANSIENT_STATUSES` gives a slot time to free up.
    """

    def __init__(
        self, message: str = "All run VM slots on this launcher are busy"
    ) -> None:
        super().__init__(message)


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

        await self._check_no_live_siblings(job_id, workdir)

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

        try:
            await self._transport.spawn_detached(marker, job_id=job_id, workdir=workdir)
        except Exception:
            # `marker` (`run.sh`) is this backend's proof a job exists (see
            # `_marker`): a spawn that never started (the launcher's `max_vms`
            # cap, a sandbox image that failed to boot, ...) must not leave it
            # behind, or a retried `create()` would short-circuit at the top
            # and report `queued` forever with nothing ever launched.
            # Removing the whole control dir clears that proof and lets the
            # retry actually relaunch.
            await self._transport.remove_tree(control_dir)
            raise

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

    async def _check_no_live_siblings(self, job_id: str, workdir: str) -> None:
        """Refuse a new run while another job's run is still `running` here.

        A workdir is one git checkout; two runs mutating it at once would
        corrupt each other's output. Every other job directory under this
        workdir's control root is checked in turn, `status()`'d only when it
        actually has a `run.sh` (a directory whose launch never got that far
        is not a run at all).
        """
        runs_root = str(PurePosixPath(workdir) / control.APP_DIR / control.RUNS_DIR)
        for sibling_id in await self._transport.list_dir(runs_root):
            if sibling_id == job_id:
                continue
            sibling_marker = self._marker(workdir, sibling_id)
            if await self._transport.file_size(sibling_marker) is None:
                continue
            sibling_status = await self.status(sibling_id, workdir)
            if sibling_status.state == "running":
                msg = "Another run is still active in this project"
                raise WorkdirBusyError(msg)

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
            pid = await self._transport.read_pid(job_id, workdir)
            if pid is not None:
                alive = await self._transport.is_alive(job_id, workdir)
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

        if state == "exited":
            # A terminal derivation, whether the exit file was already there
            # or just appeared above, is this run's one chance to free
            # whatever execution resource it held (a no-op for a plain
            # process, real work for a sandbox).
            await self._transport.release(job_id, workdir)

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

    async def _remove_storage_prefix(self, job_id: str) -> None:
        """Best-effort removal of this run's per-job cache storage prefix.

        The wrapper removes `<cache_dir>/storage/<job_id>` itself once
        snakemake exits on its own, but a cancelled or force-killed run never
        reaches that line, leaking the directory forever. `cancel` and
        `delete` call this instead, idempotent and best-effort: a failure
        here must never fail the caller's cancel or delete.
        """
        if self._config.cache_dir is None:
            return
        path = storage_prefix_path(self._config.cache_dir, job_id)
        try:
            await self._transport.remove_tree(path)
        except Exception:
            logger.warning(
                "Failed to remove storage prefix for job %s", job_id, exc_info=True
            )

    async def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        """Terminate the run, escalating to a forced kill if needed.

        A no-op, returning the current status, when the job already exited.
        """
        current = await self.status(job_id, workdir)
        if current.state == "exited":
            return current

        await self._transport.terminate(job_id, workdir)
        elapsed = 0.0
        alive = True
        while elapsed < _CANCEL_TIMEOUT:
            await asyncio.sleep(_POLL_INTERVAL)
            elapsed += _POLL_INTERVAL
            alive = await self._transport.is_alive(job_id, workdir)
            if not alive:
                break
        if alive:
            await self._transport.terminate(job_id, workdir, force=True)

        await self._transport.cancel_scheduler_jobs(workdir)
        await self._remove_storage_prefix(job_id)
        return await self.status(job_id, workdir)

    async def delete(self, job_id: str, workdir: str) -> None:
        """Cancel if still live, then remove the control directory. Nothing
        else in `workdir` is ever touched.
        """
        current = await self.status(job_id, workdir)
        if current.state != "exited":
            await self.cancel(job_id, workdir)
        await self._transport.release(job_id, workdir)
        await self._remove_storage_prefix(job_id)
        await self._transport.remove_tree(str(control.control_dir(workdir, job_id)))

    async def start(self) -> None:
        """Delegate to the transport's own startup (a no-op for process/SSH)."""
        await self._transport.start()

    async def stop(self) -> None:
        """Delegate to the transport's own teardown (a no-op for process/SSH)."""
        await self._transport.stop()

    @property
    def image_digest(self) -> str | None:
        """The transport's resolved guest image digest, set by `start()`.

        `None` for every transport but the microVM one. A cheap attribute
        read, unlike `health()`, which also probes the transport itself
        (an SSH round trip for the SSH transport) -- callers that only want
        the digest (the boot log) should read this instead.
        """
        return self._transport.image_digest

    async def health(self) -> HealthResponse:
        """This launcher's transport reachability plus its configured runtime.

        `image_digest` and `kvm_available` come from the transport, `None`
        for every transport but the microVM one. `vm_cpus`, `vm_memory_mib`,
        `max_vms` and `host_memory_mib` are only filled when `local_runtime`
        is `microvm`; every other runtime leaves them `None`.
        """
        transport_ok = await self._transport.probe()
        is_microvm = self._config.local_runtime == "microvm"
        return HealthResponse(
            status="ok" if transport_ok else "degraded",
            transport=transport_ok,
            runtime=self._config.local_runtime,
            image_digest=self._transport.image_digest,
            kvm_available=self._transport.kvm_available,
            vm_cpus=self._config.resolved_vm_cpus if is_microvm else None,
            vm_memory_mib=self._config.resolved_vm_memory_mib if is_microvm else None,
            max_vms=self._config.max_vms if is_microvm else None,
            host_memory_mib=host_memory_mib() if is_microvm else None,
        )


def build_backend(config: LauncherConfig) -> ShellBackend:
    """Build the `ShellBackend` for `config.transport`."""
    transport: Transport
    if config.transport == "process":
        if config.local_runtime == "microvm":
            try:
                from snakedispatch.transports.microvm import (  # noqa: PLC0415
                    MicroVMTransport,
                )
            except ModuleNotFoundError as exc:
                msg = "microsandbox is not installed, install the sandbox extra"
                raise LaunchError(msg) from exc
            transport = MicroVMTransport(config)
        else:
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
