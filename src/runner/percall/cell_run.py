"""run_cells: drives `cell_driver.py` through the generic `stream_script`
seam, the report cell's analogue of `run_figure_script`. Yields a `started`
event as each cell begins, one `cell` event per finished cell, and a terminal
`end` event, so the route can forward
the same stream as NDJSON without buffering the whole run.
"""

import importlib.resources
import json
import logging
from collections.abc import AsyncGenerator
from typing import Any, Literal

from pydantic import BaseModel

from runner.percall.executor import STREAM_LINE_CAP, ExecResult, Executor
from runner.percall.models import ExecConfig, ExecProject
from runner.percall.script_run import stream_script

logger = logging.getLogger(__name__)

# How much of stderr's tail rides in the `end` event's detail when a run
# ended on a failure no cell event already explained (a driver crash, not a
# reported cell failure).
_STDERR_TAIL_BYTES = 4000

# A malformed NDJSON line can itself be up to STREAM_LINE_CAP bytes; log only
# a short prefix plus the real length rather than the whole thing.
_LOG_LINE_PREFIX = 200


def _render_cap(num_bytes: int) -> str:
    mib = 1024 * 1024
    if num_bytes >= mib:
        return f"{num_bytes / mib:g} MiB"
    return f"{num_bytes / 1024:g} KiB"


_TRUNCATED_DETAIL = (
    f"a cell's output exceeded the {_render_cap(STREAM_LINE_CAP)} event cap"
)

Outcome = Literal["done", "error", "timeout"]


class CellSpec(BaseModel):
    index: int
    hash: str
    code: str


class CellRunRequest(BaseModel):
    user_id: str
    cells: list[CellSpec]
    exec: ExecConfig
    project: ExecProject


def _driver_source() -> str:
    return (
        importlib.resources.files("runner.percall")
        .joinpath("cell_driver.py")
        .read_text(encoding="utf-8")
    )


def _reduce_outcome(
    result: ExecResult | None,
    *,
    requested: int,
    received: int,
    last_ok: bool,
) -> tuple[Outcome, str | None]:
    """Reduce one run's terminal `ExecResult` plus its cell-event bookkeeping
    into the `end` event's `outcome`/`detail`.

    `done` requires every requested cell to have reported in (the driver
    emits cells in order and stops at the first failure, so
    `received == requested` is the completeness check); a run that stopped
    early *because* the last reported cell failed is the driver's own
    documented behaviour, not a missing report. Anything else that leaves
    cells unreported - a crash, an `os._exit`, a corrupted line - is `error`
    with a detail naming the gap.
    """
    complete = received == requested
    explained_stop = not complete and not last_ok

    outcome: Outcome
    detail: str | None
    if result is None:
        # stream_script always ends with one ExecResult; this is defensive,
        # not a path any real run should reach.
        outcome, detail = "error", "the driver ended without a result"
    elif result.timed_out:
        outcome, detail = "timeout", None
    elif not complete and not explained_stop:
        outcome = "error"
        if result.line_truncated:
            detail = _TRUNCATED_DETAIL
        else:
            stderr_tail = result.stderr[-_STDERR_TAIL_BYTES:] if result.stderr else None
            detail = stderr_tail or (
                f"the driver ended after reporting {received} of {requested} cell(s)"
            )
    elif not last_ok:
        # The failing cell's own event already carries the error.
        outcome, detail = "error", None
    elif result.line_truncated:
        # Every requested cell still reported ok, so this is the process
        # tripping the per-line or backlog cap after its last requested cell
        # already reported in, not a protocol problem - and `exit_code`
        # itself isn't trustworthy here: both streaming executors force it
        # to -1 whenever `line_truncated` is set, independent of the child's
        # real exit status. A stderr-only output cap leaves `line_truncated`
        # false and falls through to the exit-code check below instead.
        # Report `done`, only logging that the cap was hit.
        logger.warning(
            "cell_driver run hit the stream cap despite every requested "
            "cell reporting ok",
            extra={"cells": requested},
        )
        outcome, detail = "done", None
    elif result.exit_code != 0:
        outcome, detail = "error", (result.stderr[-_STDERR_TAIL_BYTES:] or None)
    else:
        outcome, detail = "done", None

    return outcome, detail


async def run_cells(
    executor: Executor,
    *,
    cells: list[CellSpec],
    exec_config: ExecConfig,
    project: ExecProject,
    workdir_readonly: bool = False,
) -> AsyncGenerator[dict[str, Any]]:
    """Run `cells` in one driver process and stream their outcome.

    Each cell yields a `started` event before it runs, forwarded as
    `{"event": "started", "index", "hash"}`. Every finished cell yields a
    `cell` event, forwarded verbatim from the
    driver's own NDJSON line (a line that isn't a JSON object carrying
    `index`/`hash`/`ok` is a protocol violation - logged and skipped rather
    than failing the whole run, and counted as a missing report by
    `_reduce_outcome`). Exactly one terminal `end` event follows.
    """
    networks = {n.name: n.record_path for n in project.networks if n.name}
    driver_input = json.dumps(
        {"cells": [c.model_dump() for c in cells], "networks": networks}
    )

    last_ok = True
    received = 0
    result: ExecResult | None = None

    stream = stream_script(
        executor,
        script=_driver_source(),
        input_text=driver_input,
        exec_config=exec_config,
        project=project,
        timeout=exec_config.report_run_timeout,
        workdir_readonly=workdir_readonly,
    )
    async for item in stream:
        if isinstance(item, ExecResult):
            result = item
            break
        try:
            parsed = json.loads(item)
        except json.JSONDecodeError:
            logger.warning(
                "cell_driver emitted a malformed NDJSON line",
                extra={
                    "line_prefix": item[:_LOG_LINE_PREFIX],
                    "line_length": len(item),
                },
            )
            continue
        if (
            isinstance(parsed, dict)
            and parsed.get("event") == "started"
            and {"index", "hash"} <= parsed.keys()
        ):
            yield {"event": "started", "index": parsed["index"], "hash": parsed["hash"]}
            continue
        if not (isinstance(parsed, dict) and {"index", "hash", "ok"} <= parsed.keys()):
            logger.warning(
                "cell_driver emitted a line that isn't a cell event",
                extra={
                    "line_prefix": item[:_LOG_LINE_PREFIX],
                    "line_length": len(item),
                },
            )
            continue
        received += 1
        last_ok = bool(parsed["ok"])
        yield {"event": "cell", **parsed}

    outcome, detail = _reduce_outcome(
        result, requested=len(cells), received=received, last_ok=last_ok
    )
    yield {"event": "end", "outcome": outcome, "detail": detail}
