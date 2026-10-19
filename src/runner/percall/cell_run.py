"""Drives `cell_driver.py` through the generic `stream_script` seam."""

import importlib.resources
import json
import logging
from collections.abc import AsyncGenerator

from pydantic import BaseModel

from runner.percall.cell_events import (
    CellEvent,
    CellOutcome,
    CellResult,
    CellRunEnd,
    CellStarted,
)
from runner.percall.executor import STREAM_LINE_CAP, ExecResult, Executor
from runner.percall.models import ExecConfig, ExecProject
from runner.percall.policy import MountPolicy
from runner.percall.script_run import stream_script

logger = logging.getLogger(__name__)

# The stderr tail kept in a `CellRunEnd` detail no cell event explains.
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


class CellSpec(BaseModel):
    index: int
    hash: str
    code: str


class CellRunRequest(BaseModel):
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
) -> tuple[CellOutcome, str | None]:
    """Reduce a run's `ExecResult` and cell bookkeeping into a `CellRunEnd` outcome."""
    complete = received == requested
    explained_stop = not complete and not last_ok

    outcome: CellOutcome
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
    policy: MountPolicy,
) -> AsyncGenerator[CellEvent]:
    """Run `cells` in one driver process, streaming their events."""
    networks = {n.path: n.record_path for n in project.networks}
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
        policy=policy,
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
            and isinstance(parsed.get("index"), int)
            and isinstance(parsed.get("hash"), str)
        ):
            yield CellStarted(index=parsed["index"], hash=parsed["hash"])
            continue
        if not (
            isinstance(parsed, dict)
            and isinstance(parsed.get("index"), int)
            and isinstance(parsed.get("hash"), str)
            and isinstance(parsed.get("ok"), bool)
            and isinstance(parsed.get("outputs", []), list)
        ):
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
        yield CellResult(
            index=parsed["index"],
            hash=parsed["hash"],
            ok=last_ok,
            outputs=parsed.get("outputs", []),
        )

    outcome, detail = _reduce_outcome(
        result, requested=len(cells), received=received, last_ok=last_ok
    )
    yield CellRunEnd(outcome=outcome, detail=detail)
