"""`stream_script` streams one script's stdout, fed to `python -` on stdin."""

import contextlib
from collections.abc import AsyncIterator
from pathlib import Path

from runner.calls.call import Call, ExecResult
from runner.calls.executor import Executor
from runner.calls.policy import MountPolicy


async def stream_script(
    executor: Executor,
    *,
    script: str,
    python: str,
    workdir: str,
    timeout: int,  # noqa: ASYNC109 asyncio, not trio/anyio
    output_cap: int,
    policy: MountPolicy,
) -> AsyncIterator[str | ExecResult]:
    """Stream `script`'s stdout, run by `python` in `workdir`.

    The stream is closed explicitly because it holds the workdir lock until closed.
    """
    stream = executor.stream(
        Call(
            argv=[python, "-"],
            cwd=Path(workdir),
            timeout=timeout,
            output_cap=output_cap,
            stdin=script,
            policy=policy,
        )
    )
    async with contextlib.aclosing(stream):
        async for item in stream:
            yield item
