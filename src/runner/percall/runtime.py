"""The tool-call execution runtime seam.

`build_runtime` takes the runtime name and returns the matching
`ExecRuntime`: `unsafe-process` wraps the existing unconfined `LocalExecutor`,
`disabled` refuses every call, and `microvm` lazily imports `runner.percall.vm` so
importing this module never requires the `microvm` extra. The `microvm`
runtime also needs `VmSettings` (`runner.settings`), the VM host image/sizing
settings shared with the run transport, and a `VmAdmission` capping its VMs.
"""

from collections.abc import AsyncGenerator, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

from pydantic import BaseModel

from runner.percall.executor import (
    ExecResult,
    Executor,
    ExecutorError,
    JobClass,
    LocalExecutor,
)

if TYPE_CHECKING:
    from runner.percall.admission import VmAdmission
    from runner.settings import VmSettings

Runtime = Literal["microvm", "disabled", "unsafe-process"]


class RuntimeHealth(BaseModel):
    runtime: Runtime
    image_digest: str | None = None
    kvm_available: bool | None = None


class RuntimeUnavailableError(RuntimeError):
    """The configured runtime cannot be started; the message names why."""


class ExecRuntime(Protocol):
    name: Runtime
    exec_allowed: bool

    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    def health(self) -> RuntimeHealth: ...
    def executor_for(self, user_id: str) -> Executor: ...


class DisabledExecutor:
    """The `disabled` runtime's executor: every call reports exec is off."""

    shadows_app_dir = False

    async def run(  # noqa: PLR0913 Executor protocol surface
        self,
        argv: list[str],  # noqa: ARG002 Executor protocol, unused when disabled
        cwd: Path,  # noqa: ARG002 Executor protocol, unused when disabled
        timeout: int,  # noqa: ASYNC109, ARG002 asyncio not trio; unused when disabled
        output_cap: int,  # noqa: ARG002 Executor protocol, unused when disabled
        *,
        job: JobClass = "tool",  # noqa: ARG002 Executor protocol, unused when disabled
        readonly_paths: Sequence[Path] = (),  # noqa: ARG002 Executor protocol, unused
        stage: Mapping[str, str] | None = None,  # noqa: ARG002 Executor protocol, unused
        workdir_readonly: bool = False,  # noqa: ARG002 Executor protocol, unused
        writable_paths: Sequence[Path] = (),  # noqa: ARG002 Executor protocol, unused
    ) -> ExecResult:
        return ExecResult(
            stdout="",
            stderr="Code execution is disabled on this instance.",
            exit_code=-1,
            truncated=False,
            timed_out=False,
        )

    async def stream(  # noqa: PLR0913 Executor protocol surface
        self,
        argv: list[str],  # noqa: ARG002 Executor protocol, unused when disabled
        cwd: Path,  # noqa: ARG002 Executor protocol, unused when disabled
        timeout: int,  # noqa: ASYNC109, ARG002 asyncio not trio; unused when disabled
        output_cap: int,  # noqa: ARG002 Executor protocol, unused when disabled
        *,
        job: JobClass = "tool",  # noqa: ARG002 Executor protocol, unused when disabled
        readonly_paths: Sequence[Path] = (),  # noqa: ARG002 Executor protocol, unused
        stage: Mapping[str, str] | None = None,  # noqa: ARG002 Executor protocol, unused
        workdir_readonly: bool = False,  # noqa: ARG002 Executor protocol, unused
        writable_paths: Sequence[Path] = (),  # noqa: ARG002 Executor protocol, unused
    ) -> AsyncGenerator[str | ExecResult]:
        yield ExecResult(
            stdout="",
            stderr="Code execution is disabled on this instance.",
            exit_code=-1,
            truncated=False,
            timed_out=False,
        )

    async def write_text(
        self,
        path: str,  # noqa: ARG002 Executor protocol, unused when disabled
        content: str,  # noqa: ARG002 Executor protocol, unused when disabled
        cwd: Path,  # noqa: ARG002 Executor protocol, unused when disabled
        *,
        workdir_readonly: bool = False,  # noqa: ARG002 Executor protocol, unused
    ) -> None:
        msg = "Code execution is disabled on this instance."
        raise ExecutorError(msg)


class ProcessRuntime:
    """`unsafe-process`: the unconfined host executor.

    A live run's read-only workdir is not enforced for exec here.
    """

    name: Runtime = "unsafe-process"
    exec_allowed = True

    async def start(self) -> None:
        return

    async def stop(self) -> None:
        return

    def health(self) -> RuntimeHealth:
        return RuntimeHealth(runtime="unsafe-process", kvm_available=None)

    def executor_for(self, user_id: str) -> Executor:  # noqa: ARG002 no per-user state
        return LocalExecutor()


class DisabledRuntime:
    """`disabled`: no tool call ever runs."""

    name: Runtime = "disabled"
    exec_allowed = False

    async def start(self) -> None:
        return

    async def stop(self) -> None:
        return

    def health(self) -> RuntimeHealth:
        return RuntimeHealth(runtime="disabled", kvm_available=None)

    def executor_for(self, user_id: str) -> Executor:  # noqa: ARG002 no per-user state
        return DisabledExecutor()


def build_runtime(
    name: Runtime, vm: "VmSettings", admission: "VmAdmission"
) -> ExecRuntime:
    """Build the `ExecRuntime` called `name`. `vm` and `admission` are only
    used by the `microvm` runtime, but every caller passes them: the host
    builds them together at boot."""
    if name == "unsafe-process":
        return ProcessRuntime()
    if name == "disabled":
        return DisabledRuntime()
    try:
        # Lazy: the microvm extra is optional.
        from runner.percall import vm as vm_module  # noqa: PLC0415
    except ModuleNotFoundError as e:
        # Only the missing extra is a deployment fact worth translating; a
        # renamed SDK symbol or a broken import inside runner.percall.vm is a
        # bug and surfaces as itself.
        if e.name != "microsandbox":
            raise
        msg = "microsandbox is not installed, install the microvm extra"
        raise RuntimeUnavailableError(msg) from e
    return vm_module.MicroVMRuntime(vm, admission)
