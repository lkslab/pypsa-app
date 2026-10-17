"""One assertion set over runner's per-call `Executor` protocol, across the runtimes.

The `executor` fixture parametrizes the same cases over `unsafe-process`
(`ProcessRuntime().executor()` in-process), `http` (an `ExecHostClient` over
the exec-host app over `ProcessRuntime`, on a streaming in-process ASGI
transport) and `microvm` (the session `microvm_runtime`; runs in the KVM job).
A case that passes on one runtime and not another is a gap in that runtime,
not a test bug. Where the runtimes legitimately differ (a read-only workdir is
refused by the process-backed ones and mounted read-only by the VM) the case
says so.

Every `cwd` is a subdirectory of `tmp_path`: the `http` host serves
`tmp_path` as its projects root and refuses the root itself.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from typing import TYPE_CHECKING, Any

import pytest
import pytest_asyncio

from runner.backend import ShellBackend
from runner.config import RunnerConfig
from runner.percall.executor import (
    ExecResult,
    VmBusyError,
    WorkdirReadonlyError,
    WriteRefusedError,
    stage_path,
)
from runner.percall.policy import MountPolicy
from runner.percall.runtime import ProcessRuntime, Runtime, RuntimeHealth
from runner.transports.process import ProcessTransport
from tests.helpers.agent_asgi import StreamingASGITransport
from tests.helpers.exec_host_asgi import exec_host_over_asgi, exec_host_settings

if TYPE_CHECKING:
    from collections.abc import AsyncIterator
    from pathlib import Path

    from runner.percall.executor import Executor

# What a runtime that enforces `workdir_readonly` by refusing the call looks like.
REFUSING = ("unsafe-process", "http")
# Runtimes that can answer busy from a full `VmCap`.
CAPPED = ("http", "microvm")

KINDS = [
    "unsafe-process",
    "http",
    pytest.param(
        "microvm",
        marks=[pytest.mark.kvm, pytest.mark.asyncio(loop_scope="session")],
    ),
]
CAPPED_KINDS = [
    "http",
    pytest.param(
        "microvm",
        marks=[pytest.mark.kvm, pytest.mark.asyncio(loop_scope="session")],
    ),
]


def _files_under(root: Path) -> list[Path]:
    return [p for p in root.rglob("*") if p.is_file()]


def _shell() -> ShellBackend:
    return ShellBackend(
        ProcessTransport(), RunnerConfig(local_runtime="unsafe-process")
    )


class _SlotExecutor:
    """Holds one `VmCap` slot per call, like a VM-backed executor does."""

    def __init__(self, cap: Any, hold: float) -> None:
        self.cap = cap
        self.hold = hold

    async def run(self, *args: object, **kwargs: object) -> ExecResult:
        async with self.cap.slot(
            "tool", f"call-{uuid.uuid4().hex[:8]}", wait=self.cap.busy_wait
        ):
            await asyncio.sleep(self.hold)
        return ExecResult(
            stdout="", stderr="", exit_code=0, truncated=False, timed_out=False
        )


class _SlotRuntime(ProcessRuntime):
    name: Runtime = "unsafe-process"

    def __init__(self, executor: _SlotExecutor) -> None:
        self._executor = executor

    def health(self) -> RuntimeHealth:
        return RuntimeHealth(runtime="unsafe-process", kvm_available=None)

    def executor(self) -> Executor:
        return self._executor  # type: ignore[return-value]


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    path = tmp_path / "project"
    path.mkdir()
    return path


@pytest.fixture
def microvm_executor(request: pytest.FixtureRequest) -> Executor | None:
    """The session VM runtime's executor for the `microvm` kind, else None.

    A sync fixture so the session fixture is resolved before the async
    `executor` fixture runs its own loop.
    """
    if request.node.callspec.params.get("kind") != "microvm":
        return None
    return request.getfixturevalue("microvm_runtime").executor()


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
            _shell(),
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
    # A regression waiting out the child takes 300s, a kill ~1s.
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
    """Closing mid-stream stops the command: a following call on the same
    project (which the host serializes per workdir) is not held up behind it."""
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
    """The process-backed runtimes cannot confine a command, so they refuse it;
    the VM mounts the workdir read-only and the command's write fails."""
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
    request: pytest.FixtureRequest,
) -> None:
    from runner import vmlifecycle

    busy_wait = 0.5
    other = tmp_path / "other"
    other.mkdir()
    async with contextlib.AsyncExitStack() as stack:
        if kind == "http":
            # `VmCap` lists live VMs through microsandbox; none exist here.
            async def _no_vms() -> set[str]:
                return set()

            monkeypatch.setattr(vmlifecycle, "live_vm_names", _no_vms)
            cap = vmlifecycle.VmCap(1, busy_wait)
            held = _SlotExecutor(cap, hold=3.0)
            executor: Executor = await stack.enter_async_context(
                exec_host_over_asgi(
                    _shell(),
                    _SlotRuntime(held),
                    exec_host_settings(tmp_path),
                    transport=StreamingASGITransport,
                )
            )
            sleeper = ["/bin/true"]
        else:
            runtime = request.getfixturevalue("microvm_runtime")
            cap = vmlifecycle.VmCap(1, busy_wait)
            monkeypatch.setattr(runtime, "cap", cap)
            executor = runtime.executor()
            sleeper = ["/bin/sh", "-c", "sleep 3"]

        first = asyncio.create_task(
            executor.run(sleeper, workdir, timeout=10, output_cap=1024)
        )
        for _ in range(100):
            if cap._reserved_names:
                break
            await asyncio.sleep(0.05)
        assert cap._reserved_names
        try:
            start = time.monotonic()
            with pytest.raises(VmBusyError):
                await executor.run(["/bin/true"], other, timeout=10, output_cap=1024)
            assert time.monotonic() - start < busy_wait + 5
        finally:
            await first
