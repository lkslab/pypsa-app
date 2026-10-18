"""The agent's in-loop runners, keyed by the job kinds the worker claims for them."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from pypsa_app.backend.agent.cell_job import run_cell_run
from pypsa_app.backend.agent.turn_job import run_turn

if TYPE_CHECKING:
    from pypsa_app.backend.agent.deps import InLoopRunner
    from pypsa_app.backend.services.agent.turn_log import TurnLog
    from pypsa_app.backend.services.runs.backend_registry import BackendRegistry
    from pypsa_app.backend.settings import JobKind
    from runner.percall.runtime import ExecRuntime


def agent_runners(
    *, log: TurnLog, runtime: ExecRuntime, registry: BackendRegistry
) -> dict[JobKind, InLoopRunner]:
    """The `turn` and `cell_run` runners over the worker's log, runtime and registry."""
    return {
        "turn": partial(run_turn, log=log, runtime=runtime, registry=registry),
        "cell_run": partial(run_cell_run, runtime=runtime),
    }
