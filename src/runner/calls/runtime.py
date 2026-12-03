"""The host-side tool-call runtime: `start`, `stop`, `health` and `surface`.

`surface` hands out the `CallSurface` (executor and env store) a worker's calls
run through. `build_runtime` builds `unsafe-process` only, `runner.exechost.app`
builds `microvm` from `runner.vm`.
"""

from dataclasses import dataclass, replace
from typing import Literal, Protocol

from pydantic import BaseModel

from runner.calls.budget import BudgetedExecutor, TurnBudget
from runner.calls.executor import Executor, LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.envstore import DEFAULT_INSTALL_TIMEOUT, DisabledEnvs, EnvStore, EnvSurface
from runner.errors import RuntimeUnavailableError
from runner.pixi import PixiLayout

Runtime = Literal["microvm", "unsafe-process"]


class RuntimeHealth(BaseModel):
    runtime: Runtime
    image_digest: str | None = None
    kvm_available: bool | None = None


@dataclass(frozen=True)
class CallSurface:
    executor: Executor
    envs: EnvSurface
    turn_budget: TurnBudget | None = None

    def for_turn(self) -> "CallSurface":
        """This surface, or a copy whose executor spends a fresh turn budget."""
        if self.turn_budget is None:
            return self
        return replace(self, executor=BudgetedExecutor(self.executor, self.turn_budget))


class ExecRuntime(Protocol):
    name: Runtime

    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    def health(self) -> RuntimeHealth: ...
    def surface(self) -> CallSurface: ...


class ProcessRuntime:
    """`unsafe-process`: the unconfined host executor.

    A live run's read-only workdir refuses every call, since nothing here confines it.
    """

    name: Runtime = "unsafe-process"

    def __init__(
        self,
        pixi: PixiLayout | None = None,
        pixi_path: str = "pixi",
        install_timeout: int = DEFAULT_INSTALL_TIMEOUT,
    ) -> None:
        self._pixi = pixi
        self._install_timeout = install_timeout
        self._pixi_path = pixi_path
        self._locks = WorkdirLocks()
        self._surface: CallSurface | None = None

    async def start(self) -> None:
        return

    async def stop(self) -> None:
        return

    def health(self) -> RuntimeHealth:
        return RuntimeHealth(runtime="unsafe-process", kvm_available=None)

    def surface(self) -> CallSurface:
        if self._surface is None:
            envs: EnvSurface = (
                DisabledEnvs()
                if self._pixi is None
                else EnvStore(
                    self._pixi,
                    LocalExecutor(self._pixi_path, self._locks),
                    self._pixi_path,
                    self._install_timeout,
                )
            )
            self._surface = CallSurface(
                executor=LocalExecutor(self._pixi_path, self._locks), envs=envs
            )
        return self._surface


def build_runtime(
    name: Runtime,
    *,
    pixi: PixiLayout | None = None,
    pixi_path: str = "pixi",
    install_timeout: int = DEFAULT_INSTALL_TIMEOUT,
) -> ExecRuntime:
    """Build the in-process `ExecRuntime` called `name`.

    `microvm` is not built here, the exec host assembles it with its `VmCap`.
    """
    if name == "unsafe-process":
        return ProcessRuntime(pixi, pixi_path, install_timeout)
    msg = f"no in-process runtime for {name!r}"
    raise RuntimeUnavailableError(msg)
