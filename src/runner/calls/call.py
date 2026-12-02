"""One per-call request, `Call`, and its result, `ExecResult`.

`collect` drains `Executor.stream` into one `ExecResult` for callers that want
the whole output at once.
"""

from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict

from runner.calls.policy import MountPolicy

if TYPE_CHECKING:
    from runner.calls.executor import Executor

# Only MicroVMExecutor tells the classes apart. "run" is a workflow VM, never per-call.
JobClass = Literal["tool", "dryrun", "install", "run"]


class Call(BaseModel):
    """One command to run: argv in `cwd`, bounded by `timeout` and `output_cap`.

    `stdin`, when set, is fed to the command's standard input. `drop_past_cap`
    stops yielding stdout once `output_cap` bytes have gone out, while the
    command still runs to its exit code.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    argv: list[str]
    cwd: Path
    timeout: int
    output_cap: int
    job: JobClass = "tool"
    stdin: str | None = None
    drop_past_cap: bool = False
    policy: MountPolicy = MountPolicy()


class ExecResult(BaseModel):
    stdout: str
    stderr: str
    exit_code: int
    truncated: bool
    timed_out: bool
    # set only when the per-line or backlog cap killed the run, unlike `truncated`
    line_truncated: bool = False
    # Boot start to destroy of the call's VM and its class cpus, zero without a VM.
    vm_seconds: float = 0.0
    vm_cpus: int = 0


async def collect(executor: "Executor", call: Call) -> ExecResult:
    """Run `call` to its end, joining streamed lines up to `output_cap` bytes."""
    kept = bytearray()
    capped = False
    result: ExecResult | None = None
    # Dropped at the source, since a flood of short lines outlasts the timeout.
    async for item in executor.stream(call.model_copy(update={"drop_past_cap": True})):
        if isinstance(item, ExecResult):
            result = item
        elif not capped:
            room = call.output_cap - len(kept)
            data = (item + "\n").encode()
            kept += data[:room]
            capped = len(data) > room
    if result is None:
        msg = "call stream ended without a result"
        raise RuntimeError(msg)
    return result.model_copy(
        update={
            "stdout": kept.decode(errors="ignore"),
            "truncated": result.truncated or capped,
        }
    )
