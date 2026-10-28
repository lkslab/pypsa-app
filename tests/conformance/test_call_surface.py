"""One assertion set over runner's per-call `Executor` protocol, across the runtimes.

Every `cwd` is below `tmp_path`, the `http` host refuses its projects root itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from typing import TYPE_CHECKING, Any

import pytest
import pytest_asyncio

from runner.errors import VmBusyError, WorkdirReadonlyError, WriteRefusedError
from runner.percall.executor import ExecResult, stage_path
from runner.percall.policy import MountPolicy
from runner.percall.runtime import ProcessRuntime
from tests.helpers.exec_host_asgi import (
    ExecutorRuntime,
    exec_host_over_asgi,
    exec_host_settings,
    host_shell,
)
from tests.helpers.streaming_asgi import StreamingASGITransport

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from runner.percall.executor import Executor

# Runtimes that enforce `workdir_readonly` by refusing the call.
REFUSING = ("unsafe-process", "http")

MICROVM = pytest.param(
    "microvm", marks=[pytest.mark.kvm, pytest.mark.asyncio(loop_scope="session")]
)
KINDS = ["unsafe-process", "http", MICROVM]
CAPPED_KINDS = ["http", MICROVM]


def _files_under(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file()]


class _OneSlotCap:
    """`VmCap`'s `reserve`/`release` contract over one slot, importable without KVM."""

    def __init__(self, busy_wait: float) -> None:
        self.busy_wait = busy_wait
        self._lock = asyncio.Lock()
        self._reserved: dict[str, int] = {}

    async def reserve(self, name: str, *, wait: float, busy: type[Exception]) -> None:
        try:
            await asyncio.wait_for(self._lock.acquire(), wait)
        except TimeoutError:
            raise busy("All VM slots are busy") from None
        self._reserved[name] = 1

    def release(self, name: str) -> None:
        del self._reserved[name]
        self._lock.release()


class _SlotExecutor:
    """Holds one cap slot per call, like a VM-backed executor does."""

    def __init__(self, cap: Any, hold: float) -> None:
        self.cap = cap
        self.hold = hold

    async def run(self, *args: object, **kwargs: object) -> ExecResult:
        name = f"call-{uuid.uuid4().hex[:8]}"
        await self.cap.reserve(name, wait=self.cap.busy_wait, busy=VmBusyError)
        try:
            await asyncio.sleep(self.hold)
        finally:
            self.cap.release(name)
        return ExecResult(
            stdout="", stderr="", exit_code=0, truncated=False, timed_out=False
        )


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    path = tmp_path / "project"
    path.mkdir()
    return path


@pytest.fixture
def microvm_runtime_for_kind(request: pytest.FixtureRequest) -> Any:
    """The session VM runtime for the `microvm` kind, else None."""
    if request.node.callspec.params.get("kind") != "microvm":
        return None
    return request.getfixturevalue("microvm_runtime")


@pytest.fixture
def microvm_executor(microvm_runtime_for_kind: Any) -> Executor | None:
    """The session VM runtime's executor for the `microvm` kind, else None."""
    if microvm_runtime_for_kind is None:
        return None
    return microvm_runtime_for_kind.executor()


@pytest.fixture(params=KINDS)
def kind(request: pytest.FixtureRequest) -> str:
    return request.param


@pytest_asyncio.fixture
async def executor(
    kind: str, tmp_path: Path, microvm_executor: Executor | None
) -> AsyncIterator[Executor]:
    if kind == "unsafe-process":
        yield ProcessRuntime().executor()
    elif kind == "http":
        async with exec_host_over_asgi(
            host_shell(),
            ProcessRuntime(),
            exec_host_settings(tmp_path),
            transport=StreamingASGITransport,
        ) as client:
            yield client
    else:
        assert microvm_executor is not None
        yield microvm_executor


async def test_stdout_and_exit_code(executor: Executor, workdir: Path) -> None:
    result = await executor.run(
        ["/bin/sh", "-c", "echo hi; exit 3"], workdir, timeout=10, output_cap=1024
    )

    assert result.stdout.strip() == "hi"
    assert result.exit_code == 3
    assert not result.timed_out


async def test_stderr_is_separate(executor: Executor, workdir: Path) -> None:
    result = await executor.run(
        ["/bin/sh", "-c", "echo out; echo err 1>&2"],
        workdir,
        timeout=10,
        output_cap=1024,
    )

    assert result.stdout.strip() == "out"
    assert result.stderr.strip() == "err"


async def test_timeout_kills_and_reports_timed_out(
    executor: Executor, workdir: Path
) -> None:
    start = time.monotonic()
    result = await executor.run(
        ["/bin/sh", "-c", "sleep 300"], workdir, timeout=1, output_cap=1024
    )

    assert result.timed_out
    assert time.monotonic() - start < 30


async def test_output_over_the_cap_is_truncated(
    executor: Executor, workdir: Path
) -> None:
    result = await executor.run(
        ["/bin/sh", "-c", "head -c 1000 /dev/zero | tr '\\0' a"],
        workdir,
        timeout=10,
        output_cap=100,
    )

    assert result.truncated
    assert len(result.stdout.encode()) == 100


async def test_stream_yields_lines_then_one_result(
    executor: Executor, workdir: Path
) -> None:
    items = [
        item
        async for item in executor.stream(
            ["/bin/sh", "-c", "echo a; echo b; echo c"],
            workdir,
            timeout=10,
            output_cap=1024,
        )
    ]

    assert items[:-1] == ["a", "b", "c"]
    result = items[-1]
    assert isinstance(result, ExecResult)
    assert result.exit_code == 0
    assert not result.timed_out


async def test_early_aclose_of_a_stream_ends_the_call(
    executor: Executor, workdir: Path
) -> None:
    """Closing mid-stream stops the command, so the next call is not held up."""
    stream = executor.stream(
        ["/bin/sh", "-c", "echo first; sleep 60"], workdir, timeout=120, output_cap=1024
    )
    assert await anext(stream) == "first"
    await stream.aclose()

    start = time.monotonic()
    after = await executor.run(
        ["/bin/sh", "-c", "echo ok"], workdir, timeout=20, output_cap=1024
    )

    assert after.stdout.strip() == "ok"
    assert time.monotonic() - start < 20


async def test_stage_is_visible_to_the_command_and_leaves_nothing(
    executor: Executor, workdir: Path
) -> None:
    rel = stage_path(".txt")

    result = await executor.run(
        ["/bin/sh", "-c", f"cat {rel}"],
        workdir,
        timeout=10,
        output_cap=1024,
        stage={rel: "staged content"},
    )

    assert result.stdout.strip() == "staged content"
    assert await asyncio.to_thread(_files_under, workdir) == []


async def test_write_text_lands_a_file(executor: Executor, workdir: Path) -> None:
    await executor.write_text("results/notes/summary.md", "# hi\n", workdir)

    assert (workdir / "results" / "notes" / "summary.md").read_text() == "# hi\n"


async def test_readonly_policy_refuses_write_text_outside_live_writable_dirs(
    executor: Executor, workdir: Path
) -> None:
    policy = MountPolicy(workdir_readonly=True)

    with pytest.raises(WriteRefusedError):
        await executor.write_text("notes.md", "x", workdir, policy=policy)
    await executor.write_text(".snakemake/lock", "x", workdir, policy=policy)

    assert not (workdir / "notes.md").exists()
    assert (workdir / ".snakemake" / "lock").read_text() == "x"


async def test_readonly_policy_on_run(
    kind: str, executor: Executor, workdir: Path
) -> None:
    """Process runtimes refuse the command, the VM mounts the workdir read-only."""
    policy = MountPolicy(workdir_readonly=True)
    argv = ["/bin/sh", "-c", "echo x > f"]

    if kind in REFUSING:
        with pytest.raises(WorkdirReadonlyError):
            await executor.run(
                argv, workdir, timeout=10, output_cap=1024, policy=policy
            )
    else:
        result = await executor.run(
            argv, workdir, timeout=10, output_cap=1024, policy=policy
        )
        assert result.exit_code != 0
    assert not (workdir / "f").exists()


@pytest.mark.parametrize("kind", CAPPED_KINDS)
async def test_full_cap_answers_busy_within_busy_wait(
    kind: str,
    tmp_path: Path,
    workdir: Path,
    monkeypatch: pytest.MonkeyPatch,
    microvm_runtime_for_kind: Any,
) -> None:
    busy_wait = 0.5
    other = tmp_path / "other"
    other.mkdir()
    async with contextlib.AsyncExitStack() as stack:
        if kind == "http":
            cap: Any = _OneSlotCap(busy_wait)
            held = _SlotExecutor(cap, hold=3.0)
            executor: Executor = await stack.enter_async_context(
                exec_host_over_asgi(
                    host_shell(),
                    ExecutorRuntime(held),
                    exec_host_settings(tmp_path),
                    transport=StreamingASGITransport,
                )
            )
            sleeper = ["/bin/true"]
        else:
            runtime = microvm_runtime_for_kind
            cap = type(runtime.host.cap)(1, busy_wait)
            monkeypatch.setattr(runtime.host, "cap", cap)
            executor = runtime.executor()
            sleeper = ["/bin/sh", "-c", "sleep 3"]

        first = asyncio.create_task(
            executor.run(sleeper, workdir, timeout=10, output_cap=1024)
        )
        for _ in range(100):
            if cap._reserved:
                break
            await asyncio.sleep(0.05)
        assert cap._reserved
        try:
            start = time.monotonic()
            with pytest.raises(VmBusyError):
                await executor.run(["/bin/true"], other, timeout=10, output_cap=1024)
            assert time.monotonic() - start < busy_wait + 5
        finally:
            await first
