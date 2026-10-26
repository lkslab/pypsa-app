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
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from runner import control
from runner.caching import storage_prefix_path
from runner.envstore import EnvStore
from runner.git import hardened_prefix
from runner.models import HealthResponse, JobStatusResponse, TailResponse
from runner.percall.executor import LocalExecutor
from runner.plugin import plugin_files
from runner.settings import VmSettings
from runner.snakemake_args import SnakemakeArgsError, merge, parse, render
from runner.transports.process import ProcessTransport
from runner.vmhost import host_memory_mib
from runner.wrapper import build_wrapper_script

if TYPE_CHECKING:
    from runner.config import RunnerConfig
    from runner.control import Stream
    from runner.envstore import EnvRef, EnvSurface
    from runner.models import JobCreate, JobState
    from runner.transport import Transport
    from runner.vmlifecycle import VmCap

logger = logging.getLogger(__name__)

# Cancel escalates SIGTERM -> SIGKILL after this long without the process
# group going quiet.
_CANCEL_TIMEOUT = 5.0
_POLL_INTERVAL = 0.5
# A heartbeat older than this means the wrapper is gone.
HEARTBEAT_STALE = 60.0
REASON_NEVER_STARTED = "controller never started"
_MAX_TAIL_LIMIT = 1 << 20  # 1 MiB


class JobNotFoundError(LookupError):
    """No control directory exists for this job id in this workdir."""


class LaunchError(RuntimeError):
    """A run failed to launch, or its workdir is not a git checkout."""


class LocalRunsDisabledError(RuntimeError):
    """`local_runtime` is `disabled`.

    Runs are refused outright rather than launched unconfined.
    """


class WorkdirBusyError(RuntimeError):
    """Another job's control directory in the same workdir is `running` or `queued`.

    One workdir is one git checkout, so `create` refuses a second concurrent run.
    """


class RunnerBusyError(RuntimeError):
    """Every run VM slot this backend is configured for is already held.

    Raised by the microVM transport when `max_vms` VMs are already
    live. `services/runs/compute/adapter.py` maps it to `BackendBusyError`
    (503) so the run flow's `launch` keeps polling `create` until a slot
    frees.
    """

    def __init__(
        self, message: str = "All run VM slots on this backend are busy"
    ) -> None:
        super().__init__(message)


def _vm_settings(config: RunnerConfig) -> VmSettings | None:
    """`config.vm` under the `microvm` runtime, `None` for every other
    runtime. Mirrors `transports.microvm._vm_settings`'s narrowing without
    that module's eager `microsandbox` import, which `build_backend` below
    defers until `microvm` is actually selected."""
    if config.local_runtime != "microvm":
        return None
    if config.vm is None:  # pragma: no cover, RunnerConfig enforces this
        msg = "vm settings are required for the microvm runtime"
        raise LaunchError(msg)
    return config.vm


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

        for relpath, text in plugin_files().items():
            plugin_path = str(
                control.control_file(workdir, job_id, f"{control.PLUGIN_DIR}/{relpath}")
            )
            await self._transport.write_file(plugin_path, text)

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
        if exit_text is not None and exit_text.strip():
            state = "exited"
            exit_code = int(exit_text.strip())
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
            reason=reason,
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
        """
        current = await self.status(job_id, workdir)
        if current.state == "exited":
            return current

        signalled = await self._transport.terminate(job_id, workdir)
        elapsed = 0.0
        alive = True
        while elapsed < _CANCEL_TIMEOUT:
            await asyncio.sleep(_POLL_INTERVAL)
            elapsed += _POLL_INTERVAL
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
        """The transport's resolved guest image digest, set by `start()`.

        `None` for every transport but the microVM one. A cheap attribute
        read, unlike `health()`, which also probes the transport itself.
        Callers that only want the digest (the boot log) should read this
        instead.
        """
        return self._transport.image_digest

    async def health(self) -> HealthResponse:
        """This backend's transport reachability plus its configured runtime.

        `image_digest` and `kvm_available` come from the transport, `None`
        for every transport but the microVM one. `vm_cpus`, `vm_memory_mib`,
        `max_vms` and `host_memory_mib` are only filled when `local_runtime`
        is `microvm`. Every other runtime leaves them `None`.
        """
        detail = await self._transport.probe()
        transport_ok = detail is None
        is_microvm = self._config.local_runtime == "microvm"
        vm = _vm_settings(self._config)
        return HealthResponse(
            status="ok" if transport_ok else "degraded",
            transport=transport_ok,
            runtime=self._config.local_runtime,
            detail=detail,
            image_digest=self._transport.image_digest,
            kvm_available=self._transport.kvm_available,
            vm_cpus=vm.resolved_run_cpus if vm is not None else None,
            vm_memory_mib=(
                vm.resolved_run_memory_mib(self._config.max_vms)
                if vm is not None
                else None
            ),
            max_vms=self._config.max_vms if is_microvm else None,
            host_memory_mib=host_memory_mib() if is_microvm else None,
        )


def build_backend(
    config: RunnerConfig,
    cap: VmCap | None = None,
    envs: EnvSurface | None = None,
) -> ShellBackend:
    """Build the `ShellBackend` for `config.local_runtime`.

    `microvm` needs `cap` and `envs`. Under `unsafe-process` a missing `envs`
    becomes an `EnvStore` over `config.pixi` when that is set.
    """
    transport: Transport
    if config.local_runtime == "slurm":
        msg = "slurm runs need a SlurmSshTransport"
        raise LaunchError(msg)
    if config.local_runtime == "microvm":
        try:
            from runner.transports.microvm import (  # noqa: PLC0415
                MicroVMTransport,
            )
        except ModuleNotFoundError as exc:
            msg = "microsandbox is not installed, install the microvm extra"
            raise LaunchError(msg) from exc
        if cap is None:
            msg = "a VmCap is required for the microvm runtime"
            raise LaunchError(msg)
        if envs is None:
            msg = "an env store is required for the microvm runtime"
            raise LaunchError(msg)
        transport = MicroVMTransport(config, cap)
    else:
        transport = ProcessTransport(config.launch_timeout)
        if envs is None and config.local_runtime == "unsafe-process":
            envs = _process_envs(config)
    return ShellBackend(transport, config, envs)


def _process_envs(config: RunnerConfig) -> EnvSurface | None:
    if config.pixi is None:
        return None
    return EnvStore(
        config.pixi,
        LocalExecutor(),
        config.pixi_path,
        VmSettings().install_timeout,
    )
