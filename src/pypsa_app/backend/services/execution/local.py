"""The one `LocalExec` the app builds in local mode from its settings."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from pypsa_app.backend.observability.health import Check, unconfined
from pypsa_app.backend.settings import Settings
from pypsa_app.backend.workdir.paths import pixi_store_dir
from runner.calls.budget import TurnBudget
from runner.local import LocalExec, subprocess_env
from runner.pixi import PixiLayout

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping


def build_local_exec(
    settings: Settings, environ: Mapping[str, str] | None = None
) -> LocalExec:
    """A `LocalExec` over `environ` minus every settings name and secret suffix.

    `environ` defaults to `os.environ`.
    """
    parent = os.environ if environ is None else environ
    denied = [name.upper() for name in Settings.model_fields]
    return LocalExec(
        env=subprocess_env(parent, denied),
        budget=TurnBudget(
            settings.agent_tool_call_budget,
            settings.agent_exec_timeout,
            settings.agent_turn_timeout,
            settings.agent_exec_output_cap,
        ),
        pixi_path=settings.pixi_path,
        pixi=PixiLayout.from_root(str(pixi_store_dir())),
    )


class LocalExecutorProbe:
    """`/health` probe reporting how confined the local executor is."""

    name = "local_executor"

    def __init__(self, current: Callable[[], LocalExec]) -> None:
        self._current = current

    async def check(self) -> Check:
        confinement = self._current().confinement
        if confinement == "none":
            return unconfined("no sandbox")
        msg = f"unknown confinement {confinement!r}"
        raise ValueError(msg)
