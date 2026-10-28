"""The microVM call runtime: `ExecRuntime` and `Executor` over a `VmHost`.

A call VM is one ephemeral microVM booted for one call, labelled `kind=call`,
holding a `VmCap` slot until the call ends and destroys it. `tool` calls have
no network and the image's baked `/opt/tools` env on PATH, `dryrun` has the
PUBLIC network profile and the shared pixi env store read-only, `install` has
the PUBLIC profile and only the pixi root read-write. Every model-driven write,
`write_text` and staged inputs included, goes through the guest filesystem and
the mount table of `runner.vm.mounts.call_volumes`, so no host Python writes a
project path and the read-only `.git` holds for every tool. The exec event pump
lives in `runner.vm.stream`.
"""

import asyncio
import contextlib
import logging
import tempfile
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from pathlib import Path
from uuid import uuid4

from microsandbox import ExecTimeoutError, MicrosandboxError

from runner.envstore import EnvStore
from runner.errors import VmBusyError, VmStartError, WriteRefusedError
from runner.percall.executor import ExecResult, JobClass, decode_capped, workdir_lock
from runner.percall.policy import MountPolicy
from runner.percall.runtime import Runtime, RuntimeHealth
from runner.vm.handle import Vm, VmExec, remove_shadow_root
from runner.vm.host import KIND_CALL, LABEL_KIND, VmHost
from runner.vm.mounts import call_volumes
from runner.vm.stream import (
    StreamOutcome,
    cancel_pump,
    drain_events,
    kill_after_truncation,
    pump_events,
    stream_events,
    stream_events_bounded,
)

logger = logging.getLogger(__name__)


class MicroVMRuntime:
    """The `microvm` runtime over a started `VmHost`."""

    name: Runtime = "microvm"
    exec_allowed = True

    def __init__(self, host: VmHost) -> None:
        self.host = host
        self._envs: EnvStore | None = None

    async def start(self) -> None:
        """A no-op, the host owns the image and was started first."""

    async def stop(self) -> None:
        """A no-op, every call VM destroys itself at the end of its call."""

    def health(self) -> RuntimeHealth:
        health = self.host.health()
        return RuntimeHealth(
            runtime="microvm",
            image_digest=health.image_digest,
            kvm_available=health.kvm_available,
        )

    def executor(self) -> "MicroVMExecutor":
        return MicroVMExecutor(self.host)

    def envs(self) -> EnvStore:
        """The shared env store, installing through this host's executor."""
        if self._envs is None:
            self._envs = EnvStore(
                self.host.pixi,
                MicroVMExecutor(self.host),
                "pixi",
                self.host.settings.install_timeout,
            )
        return self._envs


async def _stage_into_guest(vm: Vm, cwd: Path, stage: Mapping[str, str]) -> None:
    """Write staged inputs into the created VM before its command runs.

    A failed `mkdir` is suppressed since it resurfaces as the write's own error.
    """
    for rel, content in stage.items():
        target = cwd / rel
        for parent in reversed(target.parents):
            if parent == cwd or not parent.is_relative_to(cwd):
                continue
            with contextlib.suppress(MicrosandboxError):
                await vm.mkdir(str(parent))
        await vm.write_text(str(target), content)


# The guest's own exec timeout is only a backstop past the host deadline. Its timer
# starts before ours, so at the same value it ends an overrun exec as a plain FAILED
# event and the call is never reported as timed out.
_GUEST_TIMEOUT_SLACK = 10

# Bounds a write_text VM's lifetime, generous since no command runs inside.
_WRITE_TEXT_TIMEOUT = 60


def _staging_failed() -> ExecResult:
    """The result reported when staged inputs could not be placed in the VM."""
    return ExecResult(
        stdout="",
        stderr="The call's staged inputs could not be written into the VM",
        exit_code=-1,
        truncated=False,
        timed_out=False,
    )


def _start_failed(error: MicrosandboxError) -> ExecResult:
    """The result reported when the VM booted but its command would not start."""
    return ExecResult(
        stdout="",
        stderr=f"The command could not be started in the VM: {type(error).__name__}",
        exit_code=-1,
        truncated=False,
        timed_out=False,
    )


class MicroVMExecutor:
    """One ephemeral libkrun microVM per call, labelled `kind=call`."""

    # The guest PATH carries the pixi env.
    pixi = "pixi"

    def __init__(self, host: VmHost) -> None:
        self._host = host

    @contextlib.asynccontextmanager
    async def _call_vm(
        self,
        job: JobClass,
        cwd: Path,
        policy: MountPolicy,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        name: str,
    ) -> AsyncIterator[Vm]:
        """Boot the call's VM and destroy it on exit, a boot failure being a
        `VmStartError`.

        The slot and the shadow scratch belong to the `Vm`, so `destroy` releases both.
        """
        host = self._host
        shadow_root = Path(tempfile.mkdtemp(prefix="pypsa-app-shadow-"))
        try:
            mounts = call_volumes(
                job,
                cwd,
                shadow_root,
                pixi=host.pixi,
                settings=host.settings,
                policy=policy,
            )
        except BaseException:
            await remove_shadow_root(shadow_root, name)
            raise
        loop = asyncio.get_running_loop()
        started = loop.time()
        try:
            vm = await host.create(
                name,
                job,
                workdir=str(cwd),
                mounts=mounts,
                ephemeral=True,
                detached=False,
                labels={LABEL_KIND: KIND_CALL},
                max_duration=timeout + 30,
                idle_timeout=None,
                shadow_root=shadow_root,
                busy=VmBusyError,
                wait=host.cap.busy_wait,
            )
        except MicrosandboxError:
            logger.warning("VM failed to start", exc_info=True, extra={"vm": name})
            msg = "The VM failed to start"
            raise VmStartError(msg) from None
        logger.info(
            "VM booted",
            extra={"vm": name, "boot_seconds": round(loop.time() - started, 3)},
        )
        try:
            yield vm
        finally:
            try:
                await vm.destroy(force=True)
            except MicrosandboxError:
                logger.warning(
                    "failed to destroy VM", exc_info=True, extra={"vm": name}
                )

    async def _start_exec(
        self,
        vm: Vm,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        stage: Mapping[str, str] | None,
    ) -> VmExec | ExecResult:
        """Stage the inputs and start `argv` in `vm`, or the result for a staging or
        start failure."""
        if stage:
            try:
                await _stage_into_guest(vm, cwd, stage)
            except MicrosandboxError:
                logger.warning(
                    "failed to stage inputs into the VM",
                    exc_info=True,
                    extra={"vm": vm.name},
                )
                return _staging_failed()
        try:
            return await vm.exec_stream(
                argv[0],
                argv[1:],
                cwd=str(cwd),
                timeout=timeout + _GUEST_TIMEOUT_SLACK,
            )
        except MicrosandboxError as e:
            logger.warning(
                "VM exec failed to start", exc_info=True, extra={"vm": vm.name}
            )
            return _start_failed(e)

    async def run(
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
        *,
        job: JobClass = "tool",
        stage: Mapping[str, str] | None = None,
        policy: MountPolicy = MountPolicy(),
    ) -> ExecResult:
        resolved_cwd = cwd.resolve()  # noqa: ASYNC240 single cheap local-FS resolve
        stdout_buf = bytearray()
        stderr_buf = bytearray()
        exit_code = -1
        timed_out = False
        # Lock first, so a queued call holds no VM slot while idle.
        async with (
            workdir_lock(resolved_cwd),
            self._call_vm(
                job, resolved_cwd, policy, timeout, f"{job}-{uuid4().hex[:12]}"
            ) as vm,
        ):
            started = await self._start_exec(vm, argv, resolved_cwd, timeout, stage)
            if isinstance(started, ExecResult):
                return started
            try:
                async with asyncio.timeout(timeout):
                    exit_code = await drain_events(
                        started, output_cap, stdout_buf, stderr_buf
                    )
            except (TimeoutError, ExecTimeoutError):
                timed_out = True
                exit_code = -1
                try:
                    await started.kill()
                except MicrosandboxError:
                    logger.warning(
                        "failed to kill timed-out VM exec",
                        exc_info=True,
                        extra={"vm": vm.name},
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
        stage: Mapping[str, str] | None = None,
        policy: MountPolicy = MountPolicy(),
    ) -> AsyncGenerator[str | ExecResult]:
        resolved_cwd = cwd.resolve()  # noqa: ASYNC240 single cheap local-FS resolve
        gen = self._stream_call(
            argv, resolved_cwd, timeout, output_cap, job, stage, policy
        )
        # `async for` alone never closes an abandoned generator, leaving the VM
        # undestroyed.
        async with contextlib.aclosing(gen):
            async for item in gen:
                yield item

    async def _stream_call(
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
        job: JobClass,
        stage: Mapping[str, str] | None,
        policy: MountPolicy,
    ) -> AsyncGenerator[str | ExecResult]:
        pump: asyncio.Task[None] | None = None
        stderr_buf = bytearray()
        outcome = StreamOutcome()
        # Held, not yielded, so the VM is destroyed before the consumer sees the result.
        start_failure: ExecResult | None = None

        # Lock first, so a queued call holds no VM slot while idle.
        async with (
            workdir_lock(cwd),
            self._call_vm(job, cwd, policy, timeout, f"{job}-{uuid4().hex[:12]}") as vm,
        ):
            try:
                started = await self._start_exec(vm, argv, cwd, timeout, stage)
                if isinstance(started, ExecResult):
                    start_failure = started
                else:
                    events = stream_events(started, output_cap, stderr_buf, outcome)
                    queue: asyncio.Queue[str | None] = asyncio.Queue()
                    pump = asyncio.create_task(
                        pump_events(events, queue, outcome, started, vm.name)
                    )
                    async for line in stream_events_bounded(
                        queue, started, outcome, timeout, vm.name
                    ):
                        yield line

                    # Only an oversized single line is still unkilled here.
                    if outcome.truncated and not outcome.killed:
                        await kill_after_truncation(
                            started,
                            vm.name,
                            "failed to kill VM exec after an oversized output line",
                        )
            finally:
                if pump is not None:
                    await cancel_pump(pump)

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

    async def write_text(
        self,
        path: str,
        content: str,
        cwd: Path,
        *,
        policy: MountPolicy = MountPolicy(),
    ) -> None:
        """Write one workdir-relative file through a tool-class VM's filesystem, so the
        mount policy applies."""
        resolved_cwd = cwd.resolve()  # noqa: ASYNC240 single cheap local-FS resolve
        loop = asyncio.get_running_loop()
        async with workdir_lock(resolved_cwd):
            started = loop.time()
            async with self._call_vm(
                "tool",
                resolved_cwd,
                policy,
                _WRITE_TEXT_TIMEOUT,
                f"write-{uuid4().hex[:12]}",
            ) as vm:
                try:
                    await _stage_into_guest(vm, resolved_cwd, {path: content})
                except MicrosandboxError:
                    logger.warning(
                        "VM refused a write", exc_info=True, extra={"vm": vm.name}
                    )
                    msg = (
                        f"The write to {path!r} was refused inside the VM. "
                        "If the path is read-only there, pick a visible path "
                        "inside the project directory."
                    )
                    raise WriteRefusedError(msg) from None
                logger.info(
                    "VM write_text completed",
                    extra={
                        "vm": vm.name,
                        "write_seconds": round(loop.time() - started, 3),
                    },
                )
