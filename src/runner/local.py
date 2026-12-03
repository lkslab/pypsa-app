"""`LocalExec`, the one local executor: runs and tool calls share it.

Both get the same filtered subprocess env. Tool calls also share one set of
workdir locks and the per-turn budget. The sandbox phase adds confinement here.
"""

from collections.abc import Iterable, Mapping
from types import MappingProxyType
from typing import Literal

from runner.calls.budget import TurnBudget
from runner.calls.executor import LocalExecutor
from runner.calls.locks import WorkdirLocks
from runner.calls.runtime import CallSurface
from runner.envstore import DEFAULT_INSTALL_TIMEOUT, DisabledEnvs, EnvStore, EnvSurface
from runner.pixi import PixiLayout
from runner.transports.process import ProcessTransport

DENIED_SUFFIXES = ("_KEY", "_SECRET", "_TOKEN", "_PASSWORD")

Confinement = Literal["none"]


def subprocess_env(
    parent: Mapping[str, str], denied_names: Iterable[str]
) -> dict[str, str]:
    """`parent` minus `denied_names` and any name ending in a `DENIED_SUFFIXES`.

    Names match case-insensitively, as the settings do.
    """
    denied = {name.upper() for name in denied_names}
    return {
        name: value
        for name, value in parent.items()
        if name.upper() not in denied and not name.upper().endswith(DENIED_SUFFIXES)
    }


class LocalExec:
    """Transport and call surface over one env, one lock set and one budget."""

    confinement: Confinement = "none"

    def __init__(
        self,
        *,
        env: Mapping[str, str],
        budget: TurnBudget,
        pixi_path: str = "pixi",
        pixi: PixiLayout | None = None,
        install_timeout: int = DEFAULT_INSTALL_TIMEOUT,
    ) -> None:
        self.env: Mapping[str, str] = MappingProxyType(dict(env))
        self.budget = budget
        self._pixi_path = pixi_path
        self._pixi = pixi
        self._install_timeout = install_timeout
        self._locks = WorkdirLocks()
        self._surface: CallSurface | None = None

    def transport(self, launch_timeout: float) -> ProcessTransport:
        """A `ProcessTransport` whose runs get this seam's env."""
        return ProcessTransport(launch_timeout, env=self.env)

    def surface(self) -> CallSurface:
        """The cached `CallSurface`, carrying this seam's turn budget."""
        if self._surface is None:
            envs: EnvSurface = (
                DisabledEnvs()
                if self._pixi is None
                else EnvStore(
                    self._pixi,
                    LocalExecutor(self._pixi_path, self._locks, env=self.env),
                    self._pixi_path,
                    self._install_timeout,
                )
            )
            self._surface = CallSurface(
                executor=LocalExecutor(self._pixi_path, self._locks, env=self.env),
                envs=envs,
                turn_budget=self.budget,
            )
        return self._surface
