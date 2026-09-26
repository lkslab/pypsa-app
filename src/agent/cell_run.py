"""run_cells: drives `cell_driver.py` through the generic `stream_script`
seam, the report cell's analogue of `run_figure_script`. Yields one `cell`
event per finished cell plus a terminal `end` event, so the route can forward
the same stream as NDJSON without buffering the whole run.
"""

import importlib.resources
import json
import logging
from collections.abc import AsyncIterator
from typing import Any, Literal

from pydantic import BaseModel

from agent.executor import ExecResult, Executor
from agent.schemas import ExecConfig, ProjectDirInfo
from agent.script_run import stream_script

logger = logging.getLogger(__name__)

# How much of stderr's tail rides in the `end` event's detail when a run
# ended on a failure no cell event already explained (a driver crash, not a
# reported cell failure).
_STDERR_TAIL_BYTES = 4000

_TRUNCATED_DETAIL = "a cell's output exceeded the 8 MiB event cap"

Outcome = Literal["done", "error", "timeout"]


class CellSpec(BaseModel):
    index: int
    hash: str
    code: str


class CellRunRequest(BaseModel):
    user_id: str
    cells: list[CellSpec]
    exec: ExecConfig
    project: ProjectDirInfo


def _driver_source() -> str:
    return (
        importlib.resources.files("agent")
        .joinpath("cell_driver.py")
        .read_text(encoding="utf-8")
    )


async def run_cells(
    executor: Executor,
    *,
    cells: list[CellSpec],
    exec_config: ExecConfig,
    project: ProjectDirInfo,
) -> AsyncIterator[dict[str, Any]]:
    """Run `cells` in one driver process and stream their outcome.

    Every finished cell yields a `cell` event, forwarded verbatim from the
    driver's own NDJSON line (a malformed line is logged and skipped rather
    than failing the whole run). Exactly one terminal `end` event follows,
    reduced from the driver's own per-cell `ok` flags and the run's overall
    `ExecResult` (a timeout or an over-cap line take precedence over a plain
    cell failure, since either means the run didn't get to report on its own
    terms).
    """
    networks = {n.name: n.record_path for n in project.networks if n.name}
    driver_input = json.dumps(
        {"cells": [c.model_dump() for c in cells], "networks": networks}
    )

    last_ok = True
    saw_cell_event = False
    result: ExecResult | None = None

    stream = stream_script(
        executor,
        script=_driver_source(),
        input_text=driver_input,
        exec_config=exec_config,
        project=project,
        timeout=exec_config.timeout,
    )
    async for item in stream:
        if isinstance(item, ExecResult):
            result = item
            break
        try:
            parsed = json.loads(item)
        except json.JSONDecodeError:
            logger.warning(
                "cell_driver emitted a malformed NDJSON line", extra={"line": item}
            )
            continue
        saw_cell_event = True
        last_ok = bool(parsed.get("ok"))
        yield {"event": "cell", **parsed}

    outcome: Outcome
    detail: str | None
    if result is None:
        # stream_script always ends with one ExecResult; this is defensive,
        # not a path any real run should reach.
        outcome, detail = "error", "the driver ended without a result"
    elif result.timed_out:
        outcome, detail = "timeout", None
    elif result.truncated:
        outcome, detail = "error", _TRUNCATED_DETAIL
    elif result.exit_code != 0 or not last_ok:
        explained = saw_cell_event and not last_ok
        outcome = "error"
        detail = None if explained else (result.stderr[-_STDERR_TAIL_BYTES:] or None)
    else:
        outcome, detail = "done", None

    yield {"event": "end", "outcome": outcome, "detail": detail}
