"""Shared base for the run-execution flow modules.

``run_local.py`` and ``run_hpc.py`` each own one Prefect flow — the local
snakemake subprocess wrapper and the Snakedispatch submit/poll wrapper — and
both follow the same one-flow-run-is-one-run convention: the flow run's id
*is* ``Run.id``, so a flow takes no parameters and loads its own row instead
of being handed one, waiting out a run row that can still be in flight when a
serve loop picks the flow up.

This module holds only what both flows share: the row-not-found and
workflow-failure exceptions, the row-load retry constants, and the
flow-run-id lookup itself.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from prefect.context import FlowRunContext, get_run_context

if TYPE_CHECKING:
    import uuid


class RunNotFoundError(RuntimeError):
    """There is no runnable row behind this flow run."""


class WorkflowFailedError(RuntimeError):
    """Snakemake exited nonzero, so the flow run failed with it."""


# The run row is inserted and committed by the API request that submitted this
# flow, which can still be in flight when a serve loop picks the flow up.
_LOAD_ATTEMPTS = 10
_LOAD_INTERVAL = 0.5


def _flow_run_id() -> uuid.UUID:
    """This flow run's id, which is also the id of the run it executes."""
    context = get_run_context()
    flow_run = context.flow_run if isinstance(context, FlowRunContext) else None
    if flow_run is None:
        msg = "run flows must execute inside a flow run"
        raise RuntimeError(msg)
    return flow_run.id
