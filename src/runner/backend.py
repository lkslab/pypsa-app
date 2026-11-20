"""`ShellBackend`, runner's whole orchestration, over a `Transport`.

Every method reconstructs its answer from the run's control directory (the
path contract in `control.py`) at call time, there is no in-memory job
record, no background loop, no cache. `build_backend` is the one place a
`RunnerConfig` becomes a live `Transport`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from runner import control
from runner.caching import storage_prefix_path
from runner.calls.executor import LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.envstore import EnvStore
from runner.errors import (
    JobNotFoundError,
    LaunchError,
    LocalRunsDisabledError,
    WorkdirBusyError,
)
from runner.git import hardened_prefix
from runner.models import HealthResponse, JobStatusResponse, TailResponse
from runner.plugin import LOGGER_PACKAGE, STORAGE_PACKAGE, plugin_files
from runner.snakemake_args import SnakemakeArgsError, merge, parse, render
from runner.transports.process import ProcessTransport
from runner.wrapper import build_wrapper_script

if TYPE_CHECKING:
    from runner.config import RunnerConfig
    from runner.control import Stream
    from runner.envstore import EnvRef, EnvSurface
    from runner.models import JobCreate, JobState
    from runner.transport import Transport

logger = logging.getLogger(__name__)

# Cancel escalates SIGTERM -> SIGKILL after this many wall-clock seconds
# without the process group going quiet, overshooting by at most one poll
# interval and one liveness probe.
_CANCEL_TIMEOUT = 5.0
_POLL_INTERVAL = 0.5
# A heartbeat older than this means the wrapper is gone.
HEARTBEAT_STALE = 60.0
REASON_NEVER_STARTED = "controller never started"
REASON_UNREADABLE_EXIT = "unreadable exit file"
_MAX_TAIL_LIMIT = 1 << 20  # 1 MiB


def _parse_exit_code(text: str) -> int | None:
    """The exit code in `text`, or None when it is not an integer."""
    try:
        return int(text.strip())
    except ValueError:
        return None


def _parse_git(text: str) -> tuple[str | None, bool | None, bool]:
    """`(sha, dirty, corrupt)` from a git.json body; bad parts read as None."""
    try:
        data = json.loads(text)
    except ValueError:
        return None, None, True
    if not isinstance(data, dict):
        return None, None, True
    sha = data.get("sha")
    dirty = data.get("dirty")
    corrupt = False
    if sha is not None and not isinstance(sha, str):
        sha, corrupt = None, True
    if dirty is not None and not isinstance(dirty, bool):
        dirty, corrupt = None, True
    return sha, dirty, corrupt


class ShellBackend:
    """Create, inspect and tear down runs over one `Transport`.

    Every call takes the run's `workdir` explicitly, never stored. The
    caller, the app, owns project/workdir bookkeeping, and is the only
    place that association lives.
    """

    def __init__(
        self,
        transport: Transport,
        config: RunnerConfig,
        envs: EnvSurface | None = None,
    ) -> None:
        self._transport = transport
        self._config = config
        self._envs = envs

    async def ensure_env(self, workdir: str) -> EnvRef | None:
        """The shared env for `workdir`'s lock, `None` without a store."""
        if self._envs is None:
            return None
        return await self._envs.ensure_env(workdir)

    async def _read_text(self, path: str) -> str | None:
        """Read the whole of a small control file, or `None` if it is missing."""
        data = await self._transport.read_range(path, 0, _MAX_TAIL_LIMIT)
        if not data:
            return None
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
        if self._config.local_runtime == "disabled":
            msg = "Local runs are disabled on this backend"
            raise LocalRunsDisabledError(msg)

        workdir = spec.workdir_path
        marker = self._marker(workdir, job_id)
        if await self._transport.file_size(marker) is not None:
            return await self.status(job_id, workdir), False

        await self._check_no_live_siblings(job_id, workdir)

        await self._transport.stage(job_id, workdir, spec)

        env = await self.ensure_env(workdir)

        probe = await self._transport.run(
            f"{hardened_prefix()} git rev-parse --is-inside-work-tree", cwd=workdir
        )
        if probe.exit_status != 0:
            msg = f"workdir is not a git checkout: {workdir}"
            raise LaunchError(msg)

        sha_result = await self._transport.run(
            f"{hardened_prefix()} git rev-parse HEAD", cwd=workdir
        )
        status_result = await self._transport.run(
            f"{hardened_prefix()} git status --porcelain", cwd=workdir
        )
        if sha_result.exit_status != 0 or status_result.exit_status != 0:
            msg = f"git probe failed in workdir: {workdir}"
            raise LaunchError(msg)
        git_sha = sha_result.stdout.strip()
        git_dirty = any(line.strip() for line in status_result.stdout.splitlines())

        try:
            snakemake_args = render(
                merge(
                    parse(self._config.default_snakemake_args),
                    parse(spec.snakemake_args),
                )
            )
        except SnakemakeArgsError as exc:
            raise LaunchError(str(exc)) from exc

        configfile = await self._stage_configfile(workdir, job_id, spec.configfile)

        await self._transport.write_file(
            str(control.control_file(workdir, job_id, control.GIT_FILE)),
            json.dumps({"sha": git_sha, "dirty": git_dirty}),
        )

        for package, subdir in (
            (LOGGER_PACKAGE, control.PLUGIN_DIR),
            (STORAGE_PACKAGE, control.STORAGE_PLUGIN_DIR),
        ):
            for relpath, text in plugin_files(package).items():
                plugin_path = str(
                    control.control_file(workdir, job_id, f"{subdir}/{relpath}")
                )
                await self._transport.write_file(plugin_path, text)

        if spec.cache_token is not None:
            await self._transport.write_file(
                str(control.control_file(workdir, job_id, control.STORE_TOKEN_FILE)),
                spec.cache_token,
                private=True,
            )

        control_dir = str(control.control_dir(workdir, job_id))
        target = self._transport.target_path
        script = build_wrapper_script(
            pixi_path=await target(self._config.pixi_path),
            control_dir=await target(control_dir),
            configfile=configfile,
            snakemake_args=snakemake_args,
            job_id=job_id,
            heartbeat_interval=self._config.heartbeat_interval,
            cache_dir=(
                await target(self._config.cache_dir)
                if self._config.cache_dir is not None
                else None
            ),
            env_manifest=env.manifest_path if env is not None else None,
            cache_host=spec.cache_host,
        )
        await self._transport.write_file(marker, script, executable=True)

        try:
            await self._transport.spawn_detached(
                marker,
                job_id=job_id,
                workdir=workdir,
                max_duration=spec.max_duration_seconds,
            )
        except Exception:
            # `marker` is this backend's only proof a job exists (see
            # `_marker`). A spawn that never started must not leave it behind,
            # or a retried `create()` would report `queued` forever with
            # nothing launched. Remove the control dir so the retry can
            # actually relaunch.
            await self._transport.remove_tree(control_dir)
            raise

        return (
            JobStatusResponse(
                job_id=job_id, state="queued", git_sha=git_sha, git_dirty=git_dirty
            ),
            True,
        )

    async def _stage_configfile(
        self, workdir: str, job_id: str, configfile: str | None
    ) -> str | None:
        """The configfile the run reads, copied into its control dir when it
        lives elsewhere under `.pypsa-app`.

        A microvm run shadows `.pypsa-app` and binds back only its own control
        dir, so a configfile anywhere else under it (a bundle run's session
        config) would not exist inside the guest.
        """
        if configfile is None:
            return None
        path = PurePosixPath(workdir) / configfile
        if not path.is_relative_to(PurePosixPath(workdir) / control.APP_DIR):
            return configfile
        size = await self._transport.file_size(str(path))
        if size is None:
            msg = f"configfile not found: {configfile}"
            raise LaunchError(msg)
        if size > _MAX_TAIL_LIMIT:
            msg = f"configfile too large to stage: {configfile}"
            raise LaunchError(msg)
        data = await self._transport.read_range(str(path), 0, _MAX_TAIL_LIMIT)
        text = data.decode("utf-8", errors="replace")
        staged = control.control_file(workdir, job_id, control.CONFIG_FILE)
        await self._transport.write_file(str(staged), text)
        return str(staged.relative_to(workdir))

    async def _check_no_live_siblings(self, job_id: str, workdir: str) -> None:
        """Refuse a new run while another job's run is `running` or `queued` here.

        Only job directories that have a `run.sh` count, one whose launch never got
        that far is not a run.
        """
        runs_root = str(PurePosixPath(workdir) / control.APP_DIR / control.RUNS_DIR)
        for sibling_id in await self._transport.list_dir(runs_root):
            if sibling_id == job_id:
                continue
            sibling_marker = self._marker(workdir, sibling_id)
            if await self._transport.file_size(sibling_marker) is None:
                continue
            sibling_status = await self.status(sibling_id, workdir)
            if sibling_status.state in ("running", "queued"):
                msg = "Another run is still active in this project"
                raise WorkdirBusyError(msg)

    async def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        """This run's current state, derived fresh from its control directory."""
        if await self._transport.file_size(self._marker(workdir, job_id)) is None:
            raise JobNotFoundError(job_id)

        exit_text = await self._read_text(
            str(control.control_file(workdir, job_id, control.EXIT_FILE))
        )

        state: JobState
        exit_code: int | None = None
        never_started = False
        unreadable_exit = False
        if exit_text is not None and exit_text.strip():
            # A non-empty exit file means the wrapper finished, even if its
            # content is lost.
            state = "exited"
            exit_code = _parse_exit_code(exit_text)
            if exit_code is None:
                unreadable_exit = True
                logger.warning(
                    "Job %s: unreadable %s control file", job_id, control.EXIT_FILE
                )
        elif (
            await self._transport.file_size(
                str(control.control_file(workdir, job_id, control.CANCELLED_FILE))
            )
            is not None
        ):
            state = "exited"
        else:
            heartbeat_age = await self._transport.age(
                str(control.control_file(workdir, job_id, control.HEARTBEAT_FILE))
            )
            if heartbeat_age is not None and heartbeat_age < HEARTBEAT_STALE:
                state = "running"
            elif await self._transport.is_alive(job_id, workdir):
                state = "queued"
            else:
                state = "exited"
                never_started = heartbeat_age is None

        if state == "exited":
            # The terminal derivation is the one chance to free the run's resource.
            await self._transport.release(job_id, workdir)

        reason: str | None = None
        if state == "exited":
            reason_text = await self._read_text(
                str(control.control_file(workdir, job_id, control.REASON_FILE))
            )
            reason = (reason_text or "").strip() or None
            if never_started:
                reason = REASON_NEVER_STARTED
            elif unreadable_exit and reason is None:
                reason = REASON_UNREADABLE_EXIT

        git_sha, git_dirty = await self._read_git(job_id, workdir)

        return JobStatusResponse(
            job_id=job_id,
            state=state,
            exit_code=exit_code,
            reason=reason,
            git_sha=git_sha,
            git_dirty=git_dirty,
        )

    async def _read_git(
        self, job_id: str, workdir: str
    ) -> tuple[str | None, bool | None]:
        """The run's recorded git sha and dirty flag, None where unknown."""
        git_text = await self._read_text(
            str(control.control_file(workdir, job_id, control.GIT_FILE))
        )
        if git_text is None:
            return None, None
        git_sha, git_dirty, corrupt = _parse_git(git_text)
        if corrupt:
            logger.warning(
                "Job %s: unreadable %s control file", job_id, control.GIT_FILE
            )
        return git_sha, git_dirty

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
        `delete` call this instead, idempotent and best-effort. A failure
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
        Wall-clock time, not a poll count, bounds the soft phase, so a slow
        transport reaches the forced kill within `_CANCEL_TIMEOUT` plus at
        most one poll interval and one liveness probe.
        """
        current = await self.status(job_id, workdir)
        if current.state == "exited":
            return current

        deadline = time.monotonic() + _CANCEL_TIMEOUT
        signalled = await self._transport.terminate(job_id, workdir)
        alive = True
        while time.monotonic() < deadline:
            await asyncio.sleep(_POLL_INTERVAL)
            if not signalled:
                # A wrapper spawned just before the cancel writes its pid late.
                signalled = await self._transport.terminate(job_id, workdir)
            alive = await self._transport.is_alive(job_id, workdir)
            if not alive:
                break
        if alive:
            await self._transport.terminate(job_id, workdir, force=True)

        # The marker, not liveness, reads `exited`, so a heartbeat cannot revive it.
        await self._transport.write_file(
            str(control.control_file(workdir, job_id, control.CANCELLED_FILE)), ""
        )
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
        """Delegate to the transport's own startup (a no-op for `ProcessTransport`)."""
        await self._transport.start()

    async def stop(self) -> None:
        """Delegate to the transport's own teardown (a no-op for `ProcessTransport`)."""
        await self._transport.stop()

    @property
    def image_digest(self) -> str | None:
        """The transport's guest image digest, `None` without a microVM transport."""
        report = self._transport.vm_health()
        return report.image_digest if report else None

    async def health(self) -> HealthResponse:
        """This backend's transport reachability plus its configured runtime."""
        detail = await self._transport.probe()
        transport_ok = detail is None
        report = self._transport.vm_health()
        return HealthResponse(
            status="ok" if transport_ok else "degraded",
            transport=transport_ok,
            runtime=self._config.local_runtime,
            detail=detail,
            image_digest=report.image_digest if report else None,
            kvm_available=report.kvm_available if report else None,
            vm_cpus=report.vm_cpus if report else None,
            vm_memory_mib=report.vm_memory_mib if report else None,
            max_vms=report.max_vms if report else None,
            host_memory_mib=report.host_memory_mib if report else None,
            view_roots=report.view_roots if report else None,
        )


def build_backend(config: RunnerConfig, envs: EnvSurface | None = None) -> ShellBackend:
    """Build the `ShellBackend` for an in-process `config.local_runtime`.

    `slurm` and `microvm` runs need a caller-built transport, the exec host
    assembles the microvm one. Under `unsafe-process` a missing `envs`
    becomes an `EnvStore` over `config.pixi` when that is set.
    """
    if config.local_runtime in ("slurm", "microvm"):
        msg = f"{config.local_runtime} runs need a caller-built transport"
        raise LaunchError(msg)
    if envs is None and config.local_runtime == "unsafe-process":
        envs = _process_envs(config)
    return ShellBackend(ProcessTransport(config.launch_timeout), config, envs)


def _process_envs(config: RunnerConfig) -> EnvSurface | None:
    if config.pixi is None:
        return None
    return EnvStore(
        config.pixi,
        LocalExecutor(config.pixi_path, WorkdirLocks()),
        config.pixi_path,
        config.install_timeout,
    )
