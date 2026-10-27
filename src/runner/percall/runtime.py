"""The tool-call execution runtime seam.

`build_runtime` takes the runtime name and returns the matching
`ExecRuntime`: `unsafe-process` wraps the existing unconfined `LocalExecutor`,
`disabled` refuses every call, and `microvm` lazily imports `runner.percall.vm` so
importing this module never requires the `microvm` extra. The `microvm`
runtime also needs `VmSettings` (`runner.settings`), the VM host image/sizing
settings shared with the run transport, and the `VmCap` capping its VMs
together with the run VMs.
"""

from collections.abc import AsyncGenerator, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Protocol

from pydantic import BaseModel

from runner.envstore import DEFAULT_INSTALL_TIMEOUT, DisabledEnvs, EnvStore, EnvSurface
from runner.percall.executor import (
    ExecResult,
    Executor,
    ExecutorError,
    JobClass,
    LocalExecutor,
)
from runner.percall.policy import MountPolicy
from runner.pixi import PixiLayout

if TYPE_CHECKING:
    from runner.settings import VmSettings
    from runner.vmlifecycle import VmCap

Runtime = Literal["microvm", "disabled", "unsafe-process", "exec-host"]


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
    def executor(self) -> Executor: ...
    def envs(self) -> EnvSurface: ...


class DisabledExecutor:
    """The `disabled` runtime's executor: every call reports exec is off."""

    pixi = "pixi"

    async def run(
        self,
        argv: list[str],  # noqa: ARG002 Executor protocol, unused when disabled
        cwd: Path,  # noqa: ARG002 Executor protocol, unused when disabled
        timeout: int,  # noqa: ASYNC109, ARG002 asyncio not trio; unused when disabled
        output_cap: int,  # noqa: ARG002 Executor protocol, unused when disabled
        *,
        job: JobClass = "tool",  # noqa: ARG002 Executor protocol, unused when disabled
        stage: Mapping[str, str] | None = None,  # noqa: ARG002 Executor protocol, unused
        policy: MountPolicy = MountPolicy(),  # noqa: ARG002 Executor protocol, unused
    ) -> ExecResult:
        return ExecResult(
            stdout="",
            stderr="Code execution is disabled on this instance.",
            exit_code=-1,
            truncated=False,
            timed_out=False,
        )

    async def stream(
        self,
        argv: list[str],  # noqa: ARG002 Executor protocol, unused when disabled
        cwd: Path,  # noqa: ARG002 Executor protocol, unused when disabled
        timeout: int,  # noqa: ASYNC109, ARG002 asyncio not trio; unused when disabled
        output_cap: int,  # noqa: ARG002 Executor protocol, unused when disabled
        *,
        job: JobClass = "tool",  # noqa: ARG002 Executor protocol, unused when disabled
        stage: Mapping[str, str] | None = None,  # noqa: ARG002 Executor protocol, unused
        policy: MountPolicy = MountPolicy(),  # noqa: ARG002 Executor protocol, unused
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
        policy: MountPolicy = MountPolicy(),  # noqa: ARG002 Executor protocol, unused
    ) -> None:
        msg = "Code execution is disabled on this instance."
        raise ExecutorError(msg)


class ProcessRuntime:
    """`unsafe-process`: the unconfined host executor.

    A live run's read-only workdir is not enforced for exec here.
    """

    name: Runtime = "unsafe-process"
    exec_allowed = True

    def __init__(
        self,
        pixi: PixiLayout | None = None,
        pixi_path: str = "pixi",
        install_timeout: int = DEFAULT_INSTALL_TIMEOUT,
    ) -> None:
        self._pixi = pixi
        self._install_timeout = install_timeout
        self._pixi_path = pixi_path
        self._envs: EnvSurface | None = None

    async def start(self) -> None:
        return

    async def stop(self) -> None:
        return

    def health(self) -> RuntimeHealth:
        return RuntimeHealth(runtime="unsafe-process", kvm_available=None)

    def executor(self) -> Executor:
        return LocalExecutor(self._pixi_path)

    def envs(self) -> EnvSurface:
        if self._envs is None:
            self._envs = (
                DisabledEnvs()
                if self._pixi is None
                else EnvStore(
                    self._pixi,
                    LocalExecutor(),
                    self._pixi_path,
                    self._install_timeout,
                )
            )
        return self._envs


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

    def executor(self) -> Executor:
        return DisabledExecutor()

    def envs(self) -> EnvSurface:
        return DisabledEnvs()


def build_runtime(
    name: Runtime,
    vm: "VmSettings | None",
    cap: "VmCap | None",
    *,
    pixi: PixiLayout | None = None,
    pixi_path: str = "pixi",
    install_timeout: int = DEFAULT_INSTALL_TIMEOUT,
) -> ExecRuntime:
    """Build the `ExecRuntime` called `name`, `microvm` needing `vm` and `cap`."""
    if name == "unsafe-process":
        return ProcessRuntime(pixi, pixi_path, install_timeout)
    if name == "disabled":
        return DisabledRuntime()
    if name != "microvm":
        msg = f"no in-process runtime for {name!r}"
        raise RuntimeUnavailableError(msg)
    if cap is None:
        msg = "a VmCap is required for the microvm runtime"
        raise RuntimeUnavailableError(msg)
    if vm is None:
        msg = "VM settings are required for the microvm runtime"
        raise RuntimeUnavailableError(msg)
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
    return vm_module.MicroVMRuntime(vm, cap)
