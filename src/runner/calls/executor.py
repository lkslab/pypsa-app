"""Command execution seam for per-call execution.

`Executor.stream(call)` is the one primitive: it yields each stdout line, then
exactly one terminal `ExecResult`. `runner.calls.call.collect` gathers a stream
into one result. LocalExecutor runs commands as unconfined subprocesses on the
host; `runner.vm.executor.MicroVMExecutor` runs them in a microVM.
"""

import asyncio
import contextlib
import functools
import os
import signal
from collections.abc import AsyncGenerator, AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Protocol

from runner.calls.call import Call, ExecResult
from runner.calls.locks import WorkdirLocks
from runner.calls.policy import MountPolicy
from runner.errors import WorkdirReadonlyError

# a stdout line over this many bytes truncates the stream, never buffered unbounded
STREAM_LINE_CAP = 8 * 1024 * 1024


class Executor(Protocol):
    # head of a `pixi run` argv: a host path locally, a PATH lookup in a guest
    pixi: str

    def stream(self, call: Call) -> AsyncGenerator[str | ExecResult]: ...


def _check_exec(policy: MountPolicy) -> None:
    """Refuse a call `LocalExecutor` cannot confine, before anything spawns."""
    if policy.workdir_readonly:
        msg = (
            "A run is live on this project; code execution is unavailable "
            "until it finishes"
        )
        raise WorkdirReadonlyError(msg)


def _spawn_failure(argv: list[str], error: OSError) -> str:
    """The stderr of a command the OS could not start, naming the binary."""
    return f"could not start {argv[0]}: {error.strerror or error}"


async def _feed_stdin(stdin: asyncio.StreamWriter | None, data: bytes) -> None:
    """Write `data` to the child's stdin and close it, even if the child never reads."""
    if stdin is None:
        return
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        stdin.write(data)
        await stdin.drain()
    with contextlib.suppress(BrokenPipeError, ConnectionResetError):
        stdin.close()
        await stdin.wait_closed()


def decode_capped(data: bytearray, output_cap: int) -> tuple[str, bool]:
    truncated = len(data) > output_cap
    return data[:output_cap].decode(errors="replace"), truncated


async def _drain(
    stream: asyncio.StreamReader | None, buf: bytearray, output_cap: int
) -> None:
    """Read a stream into `buf`, draining past `output_cap` without growing it."""
    if stream is None:
        return
    while True:
        chunk = await stream.read(65536)
        if not chunk:
            return
        if len(buf) <= output_cap:
            buf.extend(chunk)


# bounds the drain wait and post-kill reap, which a stray grandchild can stall
DRAIN_TIMEOUT = 2


def _kill_process_group(proc: asyncio.subprocess.Process) -> None:
    """Best-effort SIGKILL to the whole process group.

    The pgid is `proc.pid` because every spawn uses `start_new_session=True`, and
    `os.getpgid` could resolve a recycled pid to an unrelated group.
    """
    with contextlib.suppress(ProcessLookupError):
        os.killpg(proc.pid, signal.SIGKILL)


@dataclass
class _LineStreamOutcome:
    """Out-parameter for `_stream_lines_bounded`, an async generator returns nothing."""

    timed_out: bool = False
    truncated: bool = False


async def _drain_buffered_lines(
    stdout: asyncio.StreamReader,
    outcome: _LineStreamOutcome,
) -> AsyncIterator[str]:
    """Yield the stdout buffered at the deadline kill, within `DRAIN_TIMEOUT`."""
    loop = asyncio.get_running_loop()
    drain_deadline = loop.time() + DRAIN_TIMEOUT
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
    drop_after: int | None = None,
) -> AsyncIterator[str]:
    """Yield decoded stdout lines until `timeout` bounds the child's wall clock.

    The deadline applies per read, not as one `asyncio.timeout` across yields,
    which would cancel a slow consumer instead of the child. Past `drop_after`
    bytes, stdout is drained in chunks and nothing more is yielded.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    sent = 0
    read = stdout.readline
    dropping = False
    try:
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                outcome.timed_out = proc.returncode is None
                _kill_process_group(proc)
                if not dropping:
                    async for tail_line in _drain_buffered_lines(stdout, outcome):
                        yield tail_line
                return
            try:
                line = await asyncio.wait_for(read(), timeout=remaining)
            except TimeoutError:
                outcome.timed_out = proc.returncode is None
                _kill_process_group(proc)
                if not dropping:
                    async for tail_line in _drain_buffered_lines(stdout, outcome):
                        yield tail_line
                return
            if not line:
                break
            if dropping:
                continue
            yield line.decode(errors="replace").rstrip("\n")
            sent += len(line)
            if drop_after is not None and sent > drop_after:
                dropping = True
                read = functools.partial(stdout.read, 65536)
    except ValueError:
        # a line grew past STREAM_LINE_CAP with no newline in sight
        outcome.truncated = True
        return

    remaining = deadline - loop.time()
    if remaining > 0:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(proc.wait(), timeout=remaining)
    outcome.timed_out = proc.returncode is None


class LocalExecutor:
    """Runs commands as host subprocesses, serialized per working directory."""

    def __init__(
        self,
        pixi_path: str,
        locks: WorkdirLocks,
        *,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.pixi = pixi_path
        self._locks = locks
        # uvloop refuses an env that is not a dict.
        self._env = None if env is None else dict(env)

    async def stream(self, call: Call) -> AsyncGenerator[str | ExecResult]:
        """Yield each stdout line, then one terminal `ExecResult`.

        Holds the workdir lock until the generator closes and kills the group.
        """
        _check_exec(call.policy)
        resolved_cwd = call.cwd.resolve()
        async with self._locks.lock(resolved_cwd):
            gen = self._stream_locked(call)
            async with contextlib.aclosing(gen):
                async for item in gen:
                    yield item

    async def _stream_locked(self, call: Call) -> AsyncGenerator[str | ExecResult]:
        argv, output_cap = call.argv, call.output_cap
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=call.cwd,
                env=self._env,
                stdin=(
                    asyncio.subprocess.DEVNULL
                    if call.stdin is None
                    else asyncio.subprocess.PIPE
                ),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
                limit=STREAM_LINE_CAP,
            )
        except OSError as e:
            yield ExecResult(
                stdout="",
                stderr=_spawn_failure(argv, e),
                exit_code=-1,
                truncated=False,
                timed_out=False,
            )
            return

        stdin_task = (
            None
            if call.stdin is None
            else asyncio.create_task(_feed_stdin(proc.stdin, call.stdin.encode()))
        )
        stderr_buf = bytearray()
        stderr_task = asyncio.create_task(_drain(proc.stderr, stderr_buf, output_cap))
        line_outcome = _LineStreamOutcome()

        stdout = proc.stdout
        if stdout is None:  # pragma: no cover, PIPE requested above
            msg = "subprocess stdout pipe missing"
            raise RuntimeError(msg)

        try:
            async for line in _stream_lines_bounded(
                stdout,
                proc,
                call.timeout,
                line_outcome,
                output_cap if call.drop_past_cap else None,
            ):
                yield line
            timed_out = line_outcome.timed_out
            truncated = line_outcome.truncated

            if timed_out or truncated:
                _kill_process_group(proc)
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(proc.wait(), timeout=DRAIN_TIMEOUT)

            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stderr_task, timeout=DRAIN_TIMEOUT)
        finally:
            stderr_task.cancel()
            if stdin_task is not None:
                stdin_task.cancel()
            if proc.returncode is None:
                _kill_process_group(proc)
                # reap here, since nobody else awaits it after an early aclose or cancel
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(proc.wait(), timeout=DRAIN_TIMEOUT)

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
