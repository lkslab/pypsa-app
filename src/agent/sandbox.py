"""The microVM runtime: `ExecRuntime` and `Executor` over the microsandbox SDK.

The only module in the agent service allowed to import `microsandbox` (the
`sandbox` extra). One ephemeral libkrun microVM per call, in one of two job
classes. `tool` (every tool call but the snakemake dry-run) boots the tool
sandbox image with no network, and `dryrun` (the snakemake dry-run) boots the
runner image instead, with the PUBLIC network profile and the shared pixi
cache bind-mounted in, so it resolves the project's own `pixi.lock`
environment. Both share the same workdir isolation. The workdir is
bind-mounted at its real host path so file paths round-trip unchanged, and a
throwaway empty directory is bind-mounted over `<workdir>/.pypsa-app` to hide
the app-owned state directory -- the guest sees it empty and writable, its
writes land in the throwaway scratch, and the scratch is discarded after the
call so the real app state is never exposed or touched. (A tmpfs would keep
those writes off the host disk entirely, but the SDK mounts one root-owned,
leaving the non-root guest unable to write into its own shadow.) `<workdir>/.git`
is bind-mounted read-only: the api process runs git in that same checkout
later, so the guest must never be able to plant hooks or config there. The
guest uid mirrors the host process, and admission is capped globally and per
user through `agent.admission.SandboxAdmission`.
"""

import asyncio
import contextlib
import logging
import shutil
import tempfile
from collections.abc import AsyncGenerator, AsyncIterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from microsandbox import (
    ExecEventType,
    ExecHandle,
    ExecTimeoutError,
    MicrosandboxError,
    MountConfig,
    Network,
    NetworkProfile,
    PullPolicy,
    Sandbox,
)

from agent.admission import SandboxAdmission
from agent.executor import (
    _DRAIN_TIMEOUT,  # the same deadline-vs-drain bound LocalExecutor.stream uses
    STREAM_LINE_CAP,
    ExecResult,
    JobClass,
    SandboxStartError,
    decode_capped,
    workdir_lock,
)
from agent.runtime import Runtime, RuntimeHealth, RuntimeUnavailableError
from runner.caching import output_cache_path
from runner.control import APP_DIR
from runner.vmguest import (
    GIT_DIR,
    GUEST_HOME,
    app_dir_shadow_mount,
    cache_mount,
    guest_env,
    readonly_mount,
    workdir_mount,
)
from runner.vmhost import VmHostError, check_vm_host
from runner.vmimage import PreparedImage, VmImageError
from runner.vmlaunch import (
    RUNNER_LOADED_TAG,
    VmConfigError,
    VmSpec,
    create_vm,
    make_app_dir_shadow,
    prepare_guest,
    require_pixi_cache_dir,
)

if TYPE_CHECKING:
    from agent.settings import AgentSettings
    from runner.settings import VmSettings

logger = logging.getLogger(__name__)

# The tag a loaded tarball is given for the tool-call sandbox, so start() and
# every call use the same reference regardless of what the tarball's own
# image name is. The dry-run runner shares `runner.vmlaunch.RUNNER_LOADED_TAG`
# with the run transport; this private tag is only for the separate tool
# image, until Task 4 deletes it.
_LOADED_TAG = "pypsa-app-sandbox:loaded"

# The tool-call sandbox's whole guest environment; nothing is inherited from
# the agent process.
_SANDBOX_ENV = {
    "HOME": "/tmp",  # noqa: S108 guest-side path, not a host tempfile
    "LANG": "C.UTF-8",
    "PYTHONUNBUFFERED": "1",
    "MPLBACKEND": "Agg",
}


def _pixi_cache_dir(vm: "VmSettings") -> str:
    """`vm.pixi_cache_dir`, required by both the dry-run env and its mount
    table.

    `MicroVMRuntime.start()` enforces this whenever `exec_runtime ==
    "microvm"`, the only runtime that ever builds either, so the raise below
    never actually fires; it is a `SandboxStartError` rather than
    `RuntimeUnavailableError` (a bare `RuntimeError`) so a call that somehow
    reaches it anyway still fails the one call through `_run_exec`'s `except
    ExecutorError`, not the whole turn.
    """
    try:
        return require_pixi_cache_dir(vm.pixi_cache_dir)
    except VmConfigError as e:  # pragma: no cover - start() enforces this
        msg = "VM_PIXI_CACHE_DIR is required when AGENT_EXEC_RUNTIME=microvm"
        raise SandboxStartError(msg) from e


def dryrun_env(vm: "VmSettings") -> dict[str, str]:
    """The dry-run sandbox's whole guest environment.

    Nothing is inherited from the agent process. Unlike `_SANDBOX_ENV`, this
    depends on `vm.pixi_cache_dir`, so it is built per call rather than held
    as a module constant.
    """
    return guest_env(_pixi_cache_dir(vm))


def tool_volumes(
    cwd: Path,
    shadow_root: Path,
    workdir_quota_mib: int,
    readonly_paths: Sequence[Path] = (),
) -> dict[str, MountConfig]:
    """The tool-call sandbox's mount table for one call, creating the scratch
    dirs it binds.

    The workdir is mounted at its real path. `.pypsa-app` is shadowed by an
    empty writable scratch under `shadow_root`. `.git` is the real directory
    mounted read-only, so the model can inspect history but never write
    `core.hooksPath`, `core.fsmonitor` or a hook that the api process would
    then execute when it runs git in this checkout (`services/projects/git.py`,
    same uid, so git's ownership check would not trip). A workdir with no
    checkout yet gets an empty read-only shadow instead, so the guest cannot
    pre-plant a `.git` for the later clone to inherit. `readonly_paths`
    (the project's network records) are each bound read-only at their own
    host path, guest path == host path; a path nested under the `.pypsa-app`
    shadow (a promoted network) still surfaces, since the run transport
    already relies on nested binds working the same way.
    """
    app_dir_shadow = make_app_dir_shadow(shadow_root)
    git_dir = cwd / GIT_DIR
    if not git_dir.is_dir():
        git_dir = shadow_root / "git"
        git_dir.mkdir()
    volumes = {
        str(cwd): workdir_mount(str(cwd), workdir_quota_mib),
        str(cwd / APP_DIR): app_dir_shadow_mount(app_dir_shadow),
        str(cwd / GIT_DIR): readonly_mount(str(git_dir)),
    }
    for record_path in readonly_paths:
        volumes[str(record_path)] = readonly_mount(str(record_path))
    return volumes


def dryrun_volumes(
    cwd: Path,
    shadow_root: Path,
    vm: "VmSettings",
    readonly_paths: Sequence[Path] = (),
) -> dict[str, MountConfig]:
    """The dry-run sandbox's mount table, `tool_volumes` plus the shared pixi
    cache (and, when set, the shared download and output caches).

    The output cache (`output_cache_path(vm.cache_dir)`) is bound read-only
    at its real host path: the run VM stores a cacheable rule's output there
    and symlinks it back into the workdir
    (`runner.transports.microvm.run_volumes`), so a dry-run that could not
    see the cache would dangle on that symlink and fail to stat it. It is
    created if missing so the bind never fails on a workdir whose project
    has not populated the cache yet. Unset (`vm.cache_dir` is `None`) skips
    the bind entirely, the same as an unset download cache.
    """
    volumes = tool_volumes(cwd, shadow_root, vm.workdir_quota_mib, readonly_paths)
    pixi_cache_dir = _pixi_cache_dir(vm)
    volumes[pixi_cache_dir] = cache_mount(pixi_cache_dir, vm.cache_quota_mib)
    if vm.download_cache_dir is not None:
        volumes[f"{GUEST_HOME}/.cache"] = cache_mount(
            vm.download_cache_dir, vm.cache_quota_mib
        )
    if vm.cache_dir is not None:
        output_cache_dir = output_cache_path(vm.cache_dir)
        Path(output_cache_dir).mkdir(parents=True, exist_ok=True)
        volumes[output_cache_dir] = cache_mount(
            output_cache_dir, vm.cache_quota_mib, readonly=True
        )
    return volumes


def _job_volumes(
    cwd: Path,
    shadow_root: Path,
    vm: "VmSettings",
    job: JobClass,
    readonly_paths: Sequence[Path] = (),
) -> dict[str, MountConfig]:
    """`dryrun_volumes` for the `dryrun` job class, `tool_volumes` otherwise -
    the one call `_run_locked` and `_stream_locked` share."""
    if job == "dryrun":
        return dryrun_volumes(cwd, shadow_root, vm, readonly_paths)
    return tool_volumes(cwd, shadow_root, vm.workdir_quota_mib, readonly_paths)


class MicroVMRuntime:
    """The `microvm` runtime: KVM/kernel/image checks, health, executor factory."""

    name: Runtime = "microvm"
    exec_allowed = True

    def __init__(self, settings: "AgentSettings", vm: "VmSettings") -> None:
        self.settings = settings
        self.vm = vm
        self.image: PreparedImage | None = None
        self.runner: PreparedImage | None = None
        self.admission = SandboxAdmission(
            settings.sandbox_max_vms,
            settings.sandbox_max_vms_per_user,
            settings.sandbox_admission_wait,
        )

    @property
    def image_ref(self) -> str:
        """`self.image.ref`, or `""` before `start()` has resolved it."""
        return self.image.ref if self.image is not None else ""

    @property
    def pull_policy(self) -> PullPolicy:
        """`self.image.pull_policy`, or `IF_MISSING` before `start()`."""
        if self.image is not None:
            return self.image.pull_policy
        return PullPolicy.IF_MISSING

    @property
    def image_digest(self) -> str | None:
        """`self.image.digest`, or `None` before `start()` has resolved it."""
        return self.image.digest if self.image is not None else None

    async def start(self) -> None:
        """Validate the host, then resolve and boot-probe both images, the
        tool-call sandbox and the dry-run runner.

        Host and image resolution failures (`VmHostError`/`VmImageError`,
        from the shared `runner.vmhost`/`vmimage` helpers) translate to
        `RuntimeUnavailableError` so app boot (which surfaces this message)
        tells the operator exactly what to fix. The boot probe's own failure
        keeps its own message. A missing `VM_PIXI_CACHE_DIR` is checked here
        too, ahead of either image, since neither `dryrun_env`/`dryrun_volumes`
        would otherwise get a chance to name it until a dry-run call actually
        happens.
        """
        try:
            check_vm_host()
        except VmHostError as e:
            raise RuntimeUnavailableError(str(e)) from e

        if self.vm.pixi_cache_dir is None:
            msg = "VM_PIXI_CACHE_DIR is required when AGENT_EXEC_RUNTIME=microvm"
            raise RuntimeUnavailableError(msg)

        self.image = await self._prepare_and_probe(
            self.vm.tool_image,
            _LOADED_TAG,
            "VM_TOOL_IMAGE",
            self.vm.tool_rootfs_mib,
            self.vm.tool_cpus,
            self.vm.tool_memory_mib,
        )

        self.runner = await self._prepare_and_probe(
            self.vm.image,
            RUNNER_LOADED_TAG,
            "VM_IMAGE",
            self.vm.dryrun_rootfs_mib,
            self.vm.dryrun_cpus,
            self.vm.dryrun_memory_mib,
        )

    async def _prepare_and_probe(
        self,
        image_setting: str | None,
        loaded_tag: str,
        env_var: str,
        rootfs_mib: int,
        cpus: int,
        memory_mib: int,
    ) -> PreparedImage:
        """Resolve `image_setting` to a booted image.

        Shared by the tool-call sandbox and the dry-run runner at `start()`.
        `env_var` names the setting in a config-bug message when
        `image_setting` is unset, since nothing before this checked it.
        `prepare_guest`'s own `VmImageError` (from either its `prepare_image`
        or `boot_probe` half) translates to `RuntimeUnavailableError` here.
        """
        if image_setting is None:
            msg = f"{env_var} is required when AGENT_EXEC_RUNTIME=microvm"
            raise RuntimeUnavailableError(msg)

        try:
            return await prepare_guest(
                image_setting,
                loaded_tag=loaded_tag,
                rootfs_mib=rootfs_mib,
                cpus=cpus,
                memory_mib=memory_mib,
            )
        except VmImageError as e:
            raise RuntimeUnavailableError(str(e)) from e

    async def stop(self) -> None:
        # Every sandbox is ephemeral and self-destroys at the end of the call
        # that created it (MicroVMExecutor.run's finally); nothing to release.
        return

    def health(self) -> RuntimeHealth:
        return RuntimeHealth(
            runtime="microvm",
            image_digest=self.image_digest,
            runner_image_digest=self.runner.digest if self.runner else None,
            kvm_available=True,
        )

    def executor_for(self, user_id: str) -> "MicroVMExecutor":
        return MicroVMExecutor(self, user_id)


async def _drain_events(
    handle: ExecHandle, output_cap: int, stdout_buf: bytearray, stderr_buf: bytearray
) -> int:
    """Consume one exec's event stream into the caller's buffers.

    Returns the process's exit code, or -1 once it reports FAILED (mirroring
    a shell's convention for a signal-killed command).
    """
    async for event in handle:
        if event.event_type == ExecEventType.STDOUT:
            if event.data and len(stdout_buf) <= output_cap:
                stdout_buf.extend(event.data)
        elif event.event_type == ExecEventType.STDERR:
            if event.data and len(stderr_buf) <= output_cap:
                stderr_buf.extend(event.data)
        elif event.event_type == ExecEventType.EXITED:
            return event.code if event.code is not None else -1
        elif event.event_type == ExecEventType.FAILED:
            if event.data:
                stderr_buf.extend(event.data)
            return -1
    return -1


# Caps the pump's in-flight backlog (bytes of decoded lines it has put but
# the consumer hasn't yet read) instead of bounding the queue itself: a
# bounded queue's `put` can block the pump forever if it's cancelled while
# the queue is full, and short of that it suspends the pump at exactly the
# moment a slow consumer is most likely to be hiding an EXITED/FAILED event
# the deadline check needs to see promptly. The queue is unbounded and the
# pump only ever uses `put_nowait`; once the backlog exceeds this cap the
# pump kills the exec and stops instead of continuing to buffer output
# nobody is reading.
_STREAM_BACKLOG_CAP = STREAM_LINE_CAP

# Per-item accounting the pump adds and every consumer get site subtracts
# alongside `len(line)`, so an empty or near-empty line still charges
# something: a bare `len(line)` undercounts real memory (a stripped newline
# plus the str object's and deque node's own overhead), and a stream of
# empty lines would otherwise never trip `_STREAM_BACKLOG_CAP` at all. One
# constant so the put side and the three get sides can't drift apart.
_QUEUE_ITEM_OVERHEAD = 64


@dataclass
class _StreamOutcome:
    """Out-parameter `_stream_events`, `_pump_events` and
    `_stream_events_bounded` (together with `_drain_events_after_deadline`,
    which it calls) fill in, since an async generator can't also return a
    value the way `_drain_events` does."""

    exit_code: int = -1
    truncated: bool = False
    timed_out: bool = False
    # Set the instant `_stream_events` reads the terminal event off the
    # stream, ahead of yielding or queuing anything - so the deadline-expiry
    # check below can tell a finished exec from a running one even when the
    # corresponding queue item (or the sentinel behind it) hasn't been read
    # off the queue yet.
    exited: bool = False
    # Set when `_pump_events`'s own iteration raises anything other than the
    # exec's timeout; re-raised by the consumer once it sees the sentinel, the
    # same way an exception used to propagate straight out of the pre-queue
    # direct-`anext` read.
    pump_error: Exception | None = None
    # Bytes of decoded lines the pump has put but the consumer hasn't yet
    # processed, plus `_QUEUE_ITEM_OVERHEAD` per item: the pump adds
    # `len(line) + _QUEUE_ITEM_OVERHEAD` on each put, the consumer subtracts
    # the same on each get it processes off the queue. One event loop, so no
    # locking needed. The pump compares this against `_STREAM_BACKLOG_CAP` to
    # decide whether to keep pumping.
    in_flight: int = 0
    # Set the moment the pump has killed the exec for a backlog-cap
    # truncation, so the fallback kill-on-truncated check in `_stream_locked`
    # - which handles the separate oversized-single-line case `_stream_events`
    # detects - doesn't fire a second time for a backlog already killed here.
    killed: bool = False


async def _stream_events(
    handle: ExecHandle,
    output_cap: int,
    stderr_buf: bytearray,
    outcome: _StreamOutcome,
) -> AsyncIterator[str]:
    """Consume one exec's event stream, yielding complete decoded stdout
    lines; stderr collects into `stderr_buf` and the outcome into `outcome`.

    Mirrors `_drain_events`'s event handling, split into lines instead of a
    single buffer. A line growing past `STREAM_LINE_CAP` with no newline in
    sight sets `outcome.truncated` and stops consuming, discarding the
    oversized carry. Whatever's left in `stdout_carry` with no trailing
    newline yet (a final unflushed write) is otherwise flushed as one last
    line on the way out, matching `LocalExecutor`, whose `readline()` does
    the same at EOF.
    """
    stdout_carry = bytearray()
    async for event in handle:
        if event.event_type == ExecEventType.STDOUT:
            if not event.data:
                continue
            stdout_carry.extend(event.data)
            while True:
                idx = stdout_carry.find(b"\n")
                if idx == -1:
                    break
                yield bytes(stdout_carry[:idx]).decode(errors="replace")
                del stdout_carry[: idx + 1]
            if len(stdout_carry) > STREAM_LINE_CAP:
                outcome.truncated = True
                stdout_carry.clear()
                break
        elif event.event_type == ExecEventType.STDERR:
            if event.data and len(stderr_buf) <= output_cap:
                stderr_buf.extend(event.data)
        elif event.event_type == ExecEventType.EXITED:
            outcome.exit_code = event.code if event.code is not None else -1
            outcome.exited = True
            break
        elif event.event_type == ExecEventType.FAILED:
            if event.data:
                stderr_buf.extend(event.data)
            outcome.exit_code = -1
            outcome.exited = True
            break
    if stdout_carry:
        yield bytes(stdout_carry).decode(errors="replace")


async def _kill_after_truncation(
    handle: ExecHandle, sandbox_name: str, reason: str
) -> None:
    """Best-effort kill after a truncation, backlog cap or oversized single
    line alike; the one call the pump's backlog-cap branch and
    `_stream_locked`'s fallback share."""
    try:
        await handle.kill()
    except MicrosandboxError:
        logger.warning(reason, exc_info=True, extra={"sandbox": sandbox_name})


async def _pump_events(
    events: AsyncIterator[str],
    queue: asyncio.Queue[str | None],
    outcome: _StreamOutcome,
    handle: ExecHandle,
    sandbox_name: str,
) -> None:
    """Drive `_stream_events` into `queue`, `None` marking the stream's end.

    Runs as its own task so the consumer can read through `asyncio.Queue.get`,
    which is safe to cancel - `asyncio.wait_for(anext(events), ...)` is not:
    cancelling into the generator on timeout closes it, so every read after
    that raised `StopAsyncIteration` instead of resuming it (the bug this
    replaces). `queue` is unbounded and every put here is `put_nowait`, so the
    pump itself never blocks - including the sentinel in the `finally` below,
    which used to be able to deadlock forever if the pump was cancelled while
    blocked on a full queue. Backpressure instead comes from
    `outcome.in_flight`, the byte counter shared with the consumer: once a put
    pushes it past `_STREAM_BACKLOG_CAP`, the exec is killed best-effort and
    the pump stops, the same outcome as a genuinely oversized single line
    inside `_stream_events`.

    A live sandboxed exec's own timeout (same value as the caller's
    deadline) can raise `ExecTimeoutError` out of the event iteration; that's
    as authoritative a "still running" signal as this stream gets, so it sets
    `outcome.timed_out` directly rather than leaving it to the consumer to
    infer from an empty queue. Any other exception out of the iteration - a
    transport failure, say - would otherwise end this task silently, leaving
    the consumer blocked until its own deadline; instead it's recorded on
    `outcome.pump_error` for the consumer to re-raise once it reaches the
    sentinel below, so it's raised exactly once rather than also logged here.
    """
    try:
        async for line in events:
            queue.put_nowait(line)
            outcome.in_flight += len(line) + _QUEUE_ITEM_OVERHEAD
            if outcome.in_flight > _STREAM_BACKLOG_CAP:
                outcome.truncated = True
                outcome.killed = True
                await _kill_after_truncation(
                    handle,
                    sandbox_name,
                    "failed to kill sandbox exec after exceeding the stream "
                    "backlog cap",
                )
                break
    except ExecTimeoutError:
        outcome.timed_out = True
    except Exception as e:  # noqa: BLE001 recorded for the consumer to re-raise once it reaches the sentinel, not logged here to avoid double-logging
        outcome.pump_error = e
    finally:
        queue.put_nowait(None)


def _raise_pump_error(outcome: _StreamOutcome) -> None:
    """Re-raise `_pump_events`'s recorded transport failure, if any, once the
    consumer reaches the sentinel behind it - the same way such a failure
    used to propagate straight out of the pre-queue direct-`anext` read."""
    if outcome.pump_error is not None:
        raise outcome.pump_error


async def _drain_events_after_deadline(
    queue: asyncio.Queue[str | None],
    handle: ExecHandle,
    outcome: _StreamOutcome,
    sandbox_name: str,
) -> AsyncIterator[str]:
    """Once the deadline has passed, decide whether the exec is genuinely
    still running from `outcome.exited` - set by `_stream_events` the instant
    it reads the terminal event off the stream, not by whether that event (or
    the sentinel behind it) has made it through the queue yet, so a
    slow-draining queue can't be mistaken for a still-running exec.

    `outcome.exited` true means an EXITED/FAILED event was already read ahead
    of the deadline, a normal finish; `outcome.killed` true means the pump
    already killed the exec for a backlog-cap truncation. Either way
    `outcome.timed_out` stays false, and the caller's terminal result reads
    `outcome.exit_code` in the former case. Otherwise the exec is genuinely
    still running: `outcome.timed_out` is set and it is killed best-effort
    immediately, before anything is flushed, so a chatty process is silenced
    up front rather than while the drain below is still running.

    Two flushes follow, both bounded so this can't be held open indefinitely:
    first exactly what was already queued at the moment the deadline hit -
    `queue.qsize()` snapshotted once, so a consumer pacing its reads can't
    have new puts race the drain and extend it - then, for anything still in
    flight, one absolute `_DRAIN_TIMEOUT` bound, not a fresh window per read,
    so a process still emitting output at least that often can't hold this
    open forever.
    """
    outcome.timed_out = not (outcome.exited or outcome.killed)
    if outcome.timed_out and not outcome.killed:
        try:
            await handle.kill()
        except MicrosandboxError:
            logger.warning(
                "failed to kill timed-out sandbox exec",
                exc_info=True,
                extra={"sandbox": sandbox_name},
            )

    for _ in range(queue.qsize()):
        try:
            item = queue.get_nowait()
        except asyncio.QueueEmpty:
            break
        if item is None:
            _raise_pump_error(outcome)
            return
        outcome.in_flight -= len(item) + _QUEUE_ITEM_OVERHEAD
        yield item

    loop = asyncio.get_running_loop()
    drain_deadline = loop.time() + _DRAIN_TIMEOUT
    while True:
        remaining = drain_deadline - loop.time()
        if remaining <= 0:
            return
        try:
            item = await asyncio.wait_for(queue.get(), timeout=remaining)
        except TimeoutError:
            return
        if item is None:
            _raise_pump_error(outcome)
            return
        outcome.in_flight -= len(item) + _QUEUE_ITEM_OVERHEAD
        yield item


async def _stream_events_bounded(
    queue: asyncio.Queue[str | None],
    handle: ExecHandle,
    outcome: _StreamOutcome,
    timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
    sandbox_name: str,
) -> AsyncIterator[str]:
    """Consume the pump's queue, bounded by a fixed deadline applied to each
    read separately instead of one `asyncio.timeout` spanning every yield.

    The latter arms a timer against whatever task is currently driving the
    generator, so a slow consumer working between yields would get cancelled
    instead of the sandboxed process (`LocalExecutor.stream` has the same
    fix, readline-by-readline). Time spent between yields still counts
    against the deadline. `timeout` bounds the exec's wall clock: at expiry
    it is killed immediately and `timed_out` is true iff it had not already
    finished; either way, whatever it had already produced is flushed next
    (`_drain_events_after_deadline`), under its own short absolute bound,
    before the caller yields the terminal result. On the sentinel, whether
    seen here or from that drain, a transport failure the pump recorded on
    `outcome.pump_error` is re-raised rather than silently ending the stream.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            async for line in _drain_events_after_deadline(
                queue, handle, outcome, sandbox_name
            ):
                yield line
            return
        try:
            item = await asyncio.wait_for(queue.get(), timeout=remaining)
        except TimeoutError:
            async for line in _drain_events_after_deadline(
                queue, handle, outcome, sandbox_name
            ):
                yield line
            return
        if item is None:
            _raise_pump_error(outcome)
            return
        outcome.in_flight -= len(item) + _QUEUE_ITEM_OVERHEAD
        yield item


async def _cancel_pump(pump: asyncio.Task[None]) -> None:
    """Cancel and await the event pump task, in the caller's cleanup path
    alongside the sandbox destroy it precedes.

    Belt-and-braces, not a guard against some exception reaching here:
    `_pump_events` catches every exception it can raise internally (recording
    a transport failure on `outcome.pump_error` for the consumer to re-raise,
    rather than letting it end the task), so `CancelledError` is the only
    thing `await pump` can still raise. Swallowing it is what lets
    `sandbox.destroy` and the shadow rmtree that follow in the same
    `finally` still run - the pump's queue is unbounded and every put is
    `put_nowait`, so this cancellation always completes promptly rather than
    hanging behind a blocked `put`.
    """
    pump.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await pump


async def _create_sandbox(
    sandbox_name: str,
    spec: VmSpec,
    cwd: Path,
    volumes: dict[str, MountConfig],
    timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
) -> Sandbox:
    """`create_vm` for one call, translating a boot failure to
    `SandboxStartError`; the one call `_run_locked` and `_stream_locked`
    share."""
    try:
        return await create_vm(
            sandbox_name,
            spec,
            workdir=str(cwd),
            volumes=volumes,
            ephemeral=True,
            max_duration=timeout + 30,
        )
    except MicrosandboxError:
        logger.warning(
            "sandbox failed to start", exc_info=True, extra={"sandbox": sandbox_name}
        )
        msg = "The sandbox failed to start"
        raise SandboxStartError(msg) from None


class MicroVMExecutor:
    """One ephemeral libkrun microVM per `run` call, scoped to one user."""

    def __init__(self, runtime: MicroVMRuntime, user_id: str) -> None:
        self._runtime = runtime
        self._user_id = user_id

    async def run(
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
        *,
        job: JobClass = "tool",
        readonly_paths: Sequence[Path] = (),
    ) -> ExecResult:
        resolved_cwd = cwd.resolve()  # noqa: ASYNC240 single cheap local-FS resolve
        # Workdir lock first: a call queued behind another on the same project
        # must not hold a VM slot while nothing of its own is running.
        async with (
            workdir_lock(resolved_cwd),
            self._runtime.admission.slot(self._user_id),
        ):
            return await self._run_locked(
                argv, resolved_cwd, timeout, output_cap, job, readonly_paths
            )

    def _sandbox_spec(self, job: JobClass) -> "VmSpec":
        """The per-job-class inputs to `create_vm`. Everything else
        (admission, workdir lock, ephemeral, max_duration, exec_stream, output
        cap, destroy in `finally`) is shared by every job class."""
        runtime = self._runtime
        vm = runtime.vm
        if job == "dryrun":
            runner = runtime.runner
            if runner is None:  # pragma: no cover, unreachable under microvm
                # start() requires vm.image whenever exec_runtime is microvm,
                # and always populates this from it.
                msg = "The dry-run runner image is not available"
                raise SandboxStartError(msg)
            return VmSpec(
                image=runner,
                cpus=vm.dryrun_cpus,
                memory_mib=vm.dryrun_memory_mib,
                rootfs_mib=vm.dryrun_rootfs_mib,
                network=Network.from_profiles(NetworkProfile.PUBLIC),
                env=dryrun_env(vm),
            )
        image = runtime.image
        if image is None:  # pragma: no cover, unreachable under microvm
            # start() always populates this before an executor is ever handed
            # out.
            msg = "The sandbox image is not available"
            raise SandboxStartError(msg)
        return VmSpec(
            image=image,
            cpus=vm.tool_cpus,
            memory_mib=vm.tool_memory_mib,
            rootfs_mib=vm.tool_rootfs_mib,
            network=Network.none(),
            env=_SANDBOX_ENV,
        )

    async def _run_locked(
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
        job: JobClass,
        readonly_paths: Sequence[Path] = (),
    ) -> ExecResult:
        runtime = self._runtime
        vm = runtime.vm
        spec = self._sandbox_spec(job)
        sandbox_name = f"{job}-{uuid4().hex[:12]}"
        sandbox: Sandbox | None = None
        handle: ExecHandle | None = None
        shadow_root: Path | None = None
        stdout_buf = bytearray()
        stderr_buf = bytearray()
        exit_code = -1
        timed_out = False

        try:
            # Host-uid-owned scratch holding the empty dirs `tool_volumes`/
            # `dryrun_volumes` bind over `.pypsa-app` (and `.git` when there is
            # no checkout yet). Discarded in the finally so nothing survives
            # the call.
            shadow_root = Path(tempfile.mkdtemp(prefix="pypsa-app-shadow-"))
            volumes = _job_volumes(cwd, shadow_root, vm, job, readonly_paths)
            sandbox = await _create_sandbox(sandbox_name, spec, cwd, volumes, timeout)

            try:
                handle = await sandbox.exec_stream(
                    argv[0], argv[1:], cwd=str(cwd), timeout=timeout
                )
            except MicrosandboxError as e:
                # The sandbox itself booted; only the exec inside it failed to
                # start, the same shape as LocalExecutor's missing-binary
                # OSError branch, so it comes back as a result, not a raise.
                logger.warning(
                    "sandbox exec failed to start",
                    exc_info=True,
                    extra={"sandbox": sandbox_name},
                )
                return ExecResult(
                    stdout="",
                    stderr=(
                        "The command could not be started in the sandbox: "
                        f"{type(e).__name__}"
                    ),
                    exit_code=-1,
                    truncated=False,
                    timed_out=False,
                )

            try:
                async with asyncio.timeout(timeout):
                    exit_code = await _drain_events(
                        handle, output_cap, stdout_buf, stderr_buf
                    )
            except (TimeoutError, ExecTimeoutError):
                timed_out = True
                exit_code = -1
                try:
                    await handle.kill()
                except MicrosandboxError:
                    logger.warning(
                        "failed to kill timed-out sandbox exec",
                        exc_info=True,
                        extra={"sandbox": sandbox_name},
                    )
        finally:
            if sandbox is not None:
                try:
                    await sandbox.destroy(force=True)
                except MicrosandboxError:
                    logger.warning(
                        "failed to destroy sandbox",
                        exc_info=True,
                        extra={"sandbox": sandbox_name},
                    )
            if shadow_root is not None:
                try:
                    shutil.rmtree(shadow_root)
                except OSError:
                    logger.warning(
                        "failed to remove sandbox shadow scratch",
                        exc_info=True,
                        extra={"sandbox": sandbox_name},
                    )

        stdout, stdout_truncated = decode_capped(stdout_buf, output_cap)
        stderr, stderr_truncated = decode_capped(stderr_buf, output_cap)
        return ExecResult(
            stdout=stdout,
            stderr=stderr,
            exit_code=exit_code,
            truncated=stdout_truncated or stderr_truncated,
            timed_out=timed_out,
        )

    async def stream(
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
        *,
        job: JobClass = "tool",
        readonly_paths: Sequence[Path] = (),
    ) -> AsyncGenerator[str | ExecResult]:
        resolved_cwd = cwd.resolve()  # noqa: ASYNC240 single cheap local-FS resolve
        # Workdir lock first: a call queued behind another on the same project
        # must not hold a VM slot while nothing of its own is running.
        async with (
            workdir_lock(resolved_cwd),
            self._runtime.admission.slot(self._user_id),
        ):
            gen = self._stream_locked(
                argv, resolved_cwd, timeout, output_cap, job, readonly_paths
            )
            # `async for` alone never closes an early-abandoned generator;
            # aclosing forces _stream_locked's own finally (sandbox.destroy)
            # to run the moment this generator is closed too.
            async with contextlib.aclosing(gen):
                async for item in gen:
                    yield item

    async def _stream_locked(
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
        job: JobClass,
        readonly_paths: Sequence[Path] = (),
    ) -> AsyncGenerator[str | ExecResult]:
        runtime = self._runtime
        vm = runtime.vm
        spec = self._sandbox_spec(job)
        sandbox_name = f"{job}-{uuid4().hex[:12]}"
        sandbox: Sandbox | None = None
        shadow_root: Path | None = None
        pump: asyncio.Task[None] | None = None
        stderr_buf = bytearray()
        outcome = _StreamOutcome()
        # Set on an exec-start failure instead of yielded immediately, so the
        # `finally` below destroys the sandbox before the consumer sees any
        # result, matching the normal path's own final yield.
        start_failure: ExecResult | None = None

        try:
            # Host-uid-owned scratch holding the empty dirs `tool_volumes`/
            # `dryrun_volumes` bind over `.pypsa-app` (and `.git` when there is
            # no checkout yet). Discarded in the finally so nothing survives
            # the call.
            shadow_root = Path(tempfile.mkdtemp(prefix="pypsa-app-shadow-"))
            volumes = _job_volumes(cwd, shadow_root, vm, job, readonly_paths)
            sandbox = await _create_sandbox(sandbox_name, spec, cwd, volumes, timeout)

            try:
                handle = await sandbox.exec_stream(
                    argv[0], argv[1:], cwd=str(cwd), timeout=timeout
                )
            except MicrosandboxError as e:
                # The sandbox itself booted; only the exec inside it failed to
                # start, the same shape as LocalExecutor's missing-binary
                # OSError branch, so it comes back as a result, not a raise.
                logger.warning(
                    "sandbox exec failed to start",
                    exc_info=True,
                    extra={"sandbox": sandbox_name},
                )
                start_failure = ExecResult(
                    stdout="",
                    stderr=(
                        "The command could not be started in the sandbox: "
                        f"{type(e).__name__}"
                    ),
                    exit_code=-1,
                    truncated=False,
                    timed_out=False,
                )
            else:
                events = _stream_events(handle, output_cap, stderr_buf, outcome)
                queue: asyncio.Queue[str | None] = asyncio.Queue()
                pump = asyncio.create_task(
                    _pump_events(events, queue, outcome, handle, sandbox_name)
                )
                async for line in _stream_events_bounded(
                    queue, handle, outcome, timeout, sandbox_name
                ):
                    yield line

                # the deadline-expiry path (_drain_events_after_deadline)
                # already killed the exec whenever it set outcome.timed_out,
                # and the pump already killed it directly whenever the
                # backlog cap tripped (outcome.killed); only the oversized-
                # single-line path inside _stream_events still needs one here.
                if outcome.truncated and not outcome.killed:
                    await _kill_after_truncation(
                        handle,
                        sandbox_name,
                        "failed to kill sandbox exec after an oversized output line",
                    )
        finally:
            if pump is not None:
                await _cancel_pump(pump)
            if sandbox is not None:
                try:
                    await sandbox.destroy(force=True)
                except MicrosandboxError:
                    logger.warning(
                        "failed to destroy sandbox",
                        exc_info=True,
                        extra={"sandbox": sandbox_name},
                    )
            if shadow_root is not None:
                try:
                    shutil.rmtree(shadow_root)
                except OSError:
                    logger.warning(
                        "failed to remove sandbox shadow scratch",
                        exc_info=True,
                        extra={"sandbox": sandbox_name},
                    )

        if start_failure is not None:
            yield start_failure
            return

        stderr, stderr_truncated = decode_capped(stderr_buf, output_cap)
        yield ExecResult(
            stdout="",
            stderr=stderr,
            exit_code=(
                -1 if (outcome.timed_out or outcome.truncated) else outcome.exit_code
            ),
            truncated=outcome.truncated or stderr_truncated,
            timed_out=outcome.timed_out,
            line_truncated=outcome.truncated,
        )
