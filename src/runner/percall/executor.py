"""Command execution seam for per-call execution.

LocalExecutor runs commands as unconfined subprocesses on the host. A future
gVisor-backed executor implements the same Executor protocol behind this seam.
"""

import asyncio
import contextlib
import os
import signal
from collections.abc import AsyncGenerator, AsyncIterator, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol
from uuid import uuid4

from pydantic import BaseModel

from runner.control import APP_DIR

# "dryrun" jobs run in the runner image with network and the shared pixi
# cache. "tool" jobs stay isolated with no network. Only MicroVMExecutor
# tells the two apart.
JobClass = Literal["tool", "dryrun"]

# a single stdout line over this many bytes truncates the stream instead of
# growing an unbounded buffer waiting for a newline that may never come
STREAM_LINE_CAP = 8 * 1024 * 1024

# ponytail: in-process lock dict, fine for single-process agent service
# asyncio.Lock binds to the running event loop, fine for a single-loop service
_workdir_locks: dict[Path, asyncio.Lock] = {}


class ExecResult(BaseModel):
    stdout: str
    stderr: str
    exit_code: int
    truncated: bool
    timed_out: bool
    # True only when a streaming executor's per-line or backlog cap killed the
    # run (a genuine protocol/completeness problem); a collecting `run` call
    # and a stderr-only output cap in `stream` both leave this False, so a
    # caller reducing an outcome can tell the two apart from `truncated`
    # alone, which conflates them.
    line_truncated: bool = False


class Executor(Protocol):
    # Whether a command sees the host's `<workdir>/.pypsa-app` (False) or a
    # throwaway shadow of it (True), so a caller knows when an app-dir file
    # the command must read has to be passed through `stage`.
    shadows_app_dir: bool

    async def run(  # noqa: PLR0913 Executor protocol surface
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
        *,
        job: JobClass = "tool",
        readonly_paths: Sequence[Path] = (),
        stage: Mapping[str, str] | None = None,
        workdir_readonly: bool = False,
        writable_paths: Sequence[Path] = (),
    ) -> ExecResult: ...

    def stream(  # noqa: PLR0913 Executor protocol surface
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,
        output_cap: int,
        *,
        job: JobClass = "tool",
        readonly_paths: Sequence[Path] = (),
        stage: Mapping[str, str] | None = None,
        workdir_readonly: bool = False,
        writable_paths: Sequence[Path] = (),
    ) -> AsyncGenerator[str | ExecResult]: ...

    async def write_text(
        self, path: str, content: str, cwd: Path, *, workdir_readonly: bool = False
    ) -> None: ...


class ExecutorError(Exception):
    """Base error the executor seam raises; `detail` is model-facing text."""

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.detail = detail


class VmBusyError(ExecutorError):
    """Admission could not get a VM slot within the configured wait."""


class VmStartError(ExecutorError):
    """A VM failed to start."""


class WriteRefusedError(ExecutorError):
    """The execution environment refused a `write_text`. `detail` names the path."""


def stage_path(suffix: str) -> str:
    """A fresh workdir-relative staging path for one `stage` entry.

    Staged inputs live under the app-dir (`.pypsa-app`), which the microVM
    mount table shadows with a throwaway scratch, so a staged file is
    visible to the guest command but never touches the host. The local
    backing emulates that with a real file it unlinks after the call.
    """
    return f"{APP_DIR}/.stage-{uuid4().hex}{suffix}"


def workdir_lock(cwd: Path) -> asyncio.Lock:
    """The per-workdir lock serializing execs against the same directory.

    The microVM executor reuses this so it also runs at most one call at a
    time per project directory.
    """
    return _workdir_locks.setdefault(cwd, asyncio.Lock())


def decode_capped(data: bytearray, output_cap: int) -> tuple[str, bool]:
    truncated = len(data) > output_cap
    return data[:output_cap].decode(errors="replace"), truncated


async def _drain(
    stream: asyncio.StreamReader | None, buf: bytearray, output_cap: int
) -> None:
    """Read a stream into a caller-owned buffer, kept even if the wait is cancelled.

    Keeps reading past output_cap so the child never blocks on a full pipe, but
    stops growing the buffer so a runaway child can't exhaust memory.
    """
    if stream is None:
        return
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            return
        if len(buf) <= output_cap:
            buf.extend(chunk)


# bounds the drain wait and the post-kill reap, both of which can otherwise
# stall forever on a grandchild that escaped the process group
_DRAIN_TIMEOUT = 2


def _kill_process_group(proc: asyncio.subprocess.Process) -> None:
    """Best-effort SIGKILL to the whole process group.

    Every spawn here uses `start_new_session=True`, so the pgid always equals
    `proc.pid` - no need to look it up via `os.getpgid`, which raises
    `ProcessLookupError` once asyncio has already reaped the child (killing
    the group would then silently no-op) and, worse, could resolve a recycled
    pid to an unrelated group.
    """
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)


@dataclass
class _LineStreamOutcome:
    """Out-parameter `_stream_lines_bounded` fills in, mirroring
    `runner.percall.vmstream._StreamOutcome`'s shape for the same reason: an async
    generator can't also return a value."""

    timed_out: bool = False
    truncated: bool = False


async def _drain_buffered_lines(
    stdout: asyncio.StreamReader,
    outcome: _LineStreamOutcome,
) -> AsyncIterator[str]:
    """Flush whatever's already buffered after the deadline-expiry kill, so a
    fast child with a slow consumer still gets its whole tail streamed out
    instead of it being discarded.

    Bounded by one absolute `_DRAIN_TIMEOUT`, computed once for the whole
    drain rather than re-armed per read, so a grandchild that kept writing
    until the moment it died can't hold this open past the bound. The process
    group is already dead by the time this runs, so reaching EOF is the
    expected, common case; the bound is a safety net, not the usual exit.
    """
    loop = asyncio.get_running_loop()
    drain_deadline = loop.time() + _DRAIN_TIMEOUT
    while True:
        remaining = drain_deadline - loop.time()
        if remaining <= 0:
            return
        try:
            line = await asyncio.wait_for(stdout.readline(), timeout=remaining)
        except TimeoutError:
            return
        except ValueError:
            # a line grew past STREAM_LINE_CAP with no newline in sight
            outcome.truncated = True
            return
        if not line:
            return
        yield line.decode(errors="replace").rstrip("\n")


async def _stream_lines_bounded(
    stdout: asyncio.StreamReader,
    proc: asyncio.subprocess.Process,
    timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
    outcome: _LineStreamOutcome,
) -> AsyncIterator[str]:
    """Yield decoded stdout lines bounded by a fixed deadline applied to each
    read separately, instead of one `asyncio.timeout` spanning every yield.

    The latter arms a timer against whatever task is currently driving the
    generator, so a slow consumer working between yields would get cancelled
    instead of the child (`MicroVMExecutor`'s stream has the same fix, one
    event read at a time). Time spent between yields still counts against the
    deadline. `timeout` bounds the child's wall clock: at expiry it is killed
    immediately - reaping any grandchild still holding the pipe, so EOF then
    follows promptly - and `timed_out` is true iff the child had not already
    finished; either way, whatever it had already produced is flushed next
    (`_drain_buffered_lines`), under its own short absolute bound, before the
    caller yields the terminal result. On EOF before the deadline, waits out
    whatever's left of it for the process to actually exit, rather than a
    fixed short bound, so a command that closes stdout early and keeps
    working isn't killed the moment EOF hits.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    try:
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                outcome.timed_out = proc.returncode is None
                _kill_process_group(proc)
                async for tail_line in _drain_buffered_lines(stdout, outcome):
                    yield tail_line
                return
            try:
                line = await asyncio.wait_for(stdout.readline(), timeout=remaining)
            except TimeoutError:
                outcome.timed_out = proc.returncode is None
                _kill_process_group(proc)
                async for tail_line in _drain_buffered_lines(stdout, outcome):
                    yield tail_line
                return
            if not line:
                break
            yield line.decode(errors="replace").rstrip("\n")
    except ValueError:
        # a line grew past STREAM_LINE_CAP with no newline in sight
        outcome.truncated = True
        return

    remaining = deadline - loop.time()
    if remaining > 0:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(proc.wait(), timeout=remaining)
    outcome.timed_out = proc.returncode is None


@contextlib.contextmanager
def _staged_files(cwd: Path, stage: Mapping[str, str] | None) -> Iterator[None]:
    """Write staged inputs as real files for the call's duration, the local
    emulation of the guest's app-dir shadow.

    Files are unlinked afterwards, along with any directory this staging
    itself had to create, so a workdir carries no trace of the call. A
    pre-existing directory (a real project's `.pypsa-app`) is never removed.
    """
    if not stage:
        yield
        return
    created_files: list[Path] = []
    created_dirs: list[Path] = []
    try:
        for rel, content in stage.items():
            target = cwd / rel
            for parent in reversed(target.parents):
                if parent == cwd or not parent.is_relative_to(cwd):
                    continue
                if not parent.exists():
                    parent.mkdir()
                    created_dirs.append(parent)
            target.write_text(content, encoding="utf-8")
            created_files.append(target)
        yield
    finally:
        for staged in created_files:
            staged.unlink(missing_ok=True)
        for created in reversed(created_dirs):
            with contextlib.suppress(OSError):
                created.rmdir()


class LocalExecutor:
    """Runs commands as host subprocesses, serialized per working directory."""

    shadows_app_dir = False

    async def run(  # noqa: PLR0913 Executor protocol surface
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
        *,
        job: JobClass = "tool",  # noqa: ARG002 required by Executor protocol, unused here
        readonly_paths: Sequence[Path] = (),  # noqa: ARG002 host paths are readable as-is
        stage: Mapping[str, str] | None = None,
        workdir_readonly: bool = False,  # noqa: ARG002 no mount table here; the file tools and routes hold the line
        writable_paths: Sequence[Path] = (),  # noqa: ARG002 host paths are writable as-is
    ) -> ExecResult:
        resolved_cwd = cwd.resolve()  # noqa: ASYNC240 single cheap local-FS resolve, acceptable
        lock = workdir_lock(resolved_cwd)
        async with lock:
            with _staged_files(cwd, stage):
                return await self._run_locked(argv, cwd, timeout, output_cap)

    async def write_text(
        self,
        path: str,
        content: str,
        cwd: Path,
        *,
        workdir_readonly: bool = False,  # noqa: ARG002 no mount table here; the file tools refuse first
    ) -> None:
        """Write one workdir-relative file to disk.

        No policy here. Path checks are the calling tool's guard, and under
        this backing the host filesystem is the execution environment.
        """
        target = cwd / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    async def _run_locked(
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
    ) -> ExecResult:
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as e:
            # a missing binary is a tool result the caller reports, not a turn failure
            return ExecResult(
                stdout="", stderr=str(e), exit_code=-1, truncated=False, timed_out=False
            )
        stdout_buf = bytearray()
        stderr_buf = bytearray()
        stdout_task = asyncio.create_task(_drain(proc.stdout, stdout_buf, output_cap))
        stderr_task = asyncio.create_task(_drain(proc.stderr, stderr_buf, output_cap))

        try:
            # a successful command behind an escaped, pipe-holding grandchild
            # still waits out timeout + the drain bound below before returning,
            # since Process.wait keys on pipe EOF, not just process exit
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(proc.wait(), timeout=timeout)

            # wait_for can time out on a pipe an orphaned grandchild still holds
            # open even though the process itself already exited, so returncode
            # is the source of truth for whether it's genuinely still running.
            timed_out = proc.returncode is None
            if timed_out:
                _kill_process_group(proc)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(proc.wait(), timeout=_DRAIN_TIMEOUT)

            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(
                    asyncio.gather(stdout_task, stderr_task), timeout=_DRAIN_TIMEOUT
                )
        finally:
            stdout_task.cancel()
            stderr_task.cancel()
            if proc.returncode is None:
                _kill_process_group(proc)

        exit_code = -1 if timed_out else proc.returncode

        stdout, stdout_truncated = decode_capped(stdout_buf, output_cap)
        stderr, stderr_truncated = decode_capped(stderr_buf, output_cap)

        return ExecResult(
            stdout=stdout,
            stderr=stderr,
            exit_code=exit_code,
            truncated=stdout_truncated or stderr_truncated,
            timed_out=timed_out,
        )

    async def stream(  # noqa: PLR0913 Executor protocol surface
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
        *,
        job: JobClass = "tool",  # noqa: ARG002 required by Executor protocol, unused here
        readonly_paths: Sequence[Path] = (),  # noqa: ARG002 host paths are readable as-is
        stage: Mapping[str, str] | None = None,
        workdir_readonly: bool = False,  # noqa: ARG002 no mount table here; the file tools and routes hold the line
        writable_paths: Sequence[Path] = (),  # noqa: ARG002 host paths are writable as-is
    ) -> AsyncGenerator[str | ExecResult]:
        """Yield each stdout line as it arrives, then exactly one terminal
        `ExecResult`.

        Holds the workdir lock (and any staged files) for the generator's
        whole life; closing the generator early (`aclose`) unwinds through
        `_stream_locked`'s `finally` the same way a timeout does, killing the
        process group.
        """
        resolved_cwd = cwd.resolve()  # noqa: ASYNC240 single cheap local-FS resolve, acceptable
        async with workdir_lock(resolved_cwd):
            with _staged_files(cwd, stage):
                gen = self._stream_locked(argv, cwd, timeout, output_cap)
                async with contextlib.aclosing(gen):
                    async for item in gen:
                        yield item

    async def _stream_locked(
        self,
        argv: list[str],
        cwd: Path,
        timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
        output_cap: int,
    ) -> AsyncGenerator[str | ExecResult]:
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
                limit=STREAM_LINE_CAP,
            )
        except OSError as e:
            yield ExecResult(
                stdout="",
                stderr=str(e),
                exit_code=-1,
                truncated=False,
                timed_out=False,
            )
            return

        stderr_buf = bytearray()
        stderr_task = asyncio.create_task(_drain(proc.stderr, stderr_buf, output_cap))
        line_outcome = _LineStreamOutcome()

        stdout = proc.stdout
        if stdout is None:  # pragma: no cover, PIPE requested above
            msg = "subprocess stdout pipe missing"
            raise RuntimeError(msg)

        try:
            async for line in _stream_lines_bounded(
                stdout, proc, timeout, line_outcome
            ):
                yield line
            timed_out = line_outcome.timed_out
            truncated = line_outcome.truncated

            if timed_out or truncated:
                _kill_process_group(proc)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(proc.wait(), timeout=_DRAIN_TIMEOUT)

            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stderr_task, timeout=_DRAIN_TIMEOUT)
        finally:
            stderr_task.cancel()
            if proc.returncode is None:
                _kill_process_group(proc)
                # reap it here: on an early aclose or a cancel nobody else
                # awaits the process, leaving a zombie until the loop runs
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(proc.wait(), timeout=_DRAIN_TIMEOUT)

        returncode = proc.returncode
        exit_code = -1 if (timed_out or truncated or returncode is None) else returncode
        stderr, stderr_truncated = decode_capped(stderr_buf, output_cap)
        yield ExecResult(
            stdout="",
            stderr=stderr,
            exit_code=exit_code,
            truncated=truncated or stderr_truncated,
            timed_out=timed_out,
            line_truncated=truncated,
        )
