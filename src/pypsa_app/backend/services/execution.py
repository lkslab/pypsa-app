"""The backend's client of runner's per-call execution shape.

Figure-script and report-cell runs execute through `runner.percall`: in-process
with a `LocalExecutor` in local mode, else over HTTP against the execution
host, which is the agent service container (it holds `/dev/kvm`) at
`settings.agent_service_url`. Failures raise `ExecutionHostError`.
"""

import contextlib
import json
from collections.abc import AsyncIterator
from http import HTTPStatus
from typing import Any

import httpx
from pydantic import ValidationError

from pypsa_app.backend.errors import DomainError
from pypsa_app.backend.settings import settings
from runner.percall.cell_run import CellRunRequest, run_cells
from runner.percall.executor import ExecutorError, LocalExecutor
from runner.percall.figure_run import (
    FigureRunRequest,
    FigureRunResult,
)
from runner.percall.figure_run import (
    run_figure_script as run_figure_script_local,
)

_TIMEOUT = httpx.Timeout(10.0, read=None)


class ExecutionHostError(DomainError):
    """Error reaching or running on the execution host."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail, status_code=status_code)


def _url(path: str) -> str:
    return f"{(settings.agent_service_url or '').rstrip('/')}{path}"


async def run_figure_script(request: FigureRunRequest) -> FigureRunResult:
    """Run one figure script: in-process in local mode, else POST to the
    execution host's `/figures/run` route."""
    if settings.is_local:
        try:
            return await run_figure_script_local(
                LocalExecutor(),
                script=request.script,
                exec_config=request.exec,
                project=request.project,
                workdir_readonly=request.project.live_run_id is not None,
            )
        except ExecutorError as e:
            raise ExecutionHostError(503, e.detail) from e
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as http_client:
            response = await http_client.post(
                _url("/figures/run"), json=request.model_dump(mode="json")
            )
        if response.status_code >= HTTPStatus.BAD_REQUEST:
            raise ExecutionHostError(
                502, f"Execution host error: {response.text[:500]}"
            )
        return FigureRunResult.model_validate(response.json())
    except httpx.ConnectError as e:
        raise ExecutionHostError(503, "Execution host is unreachable") from e
    except httpx.TimeoutException as e:
        raise ExecutionHostError(504, "Execution host request timed out") from e
    except httpx.TransportError as e:
        raise ExecutionHostError(502, "Execution host connection dropped") from e
    except (ValueError, ValidationError) as e:
        raise ExecutionHostError(502, "Execution host sent a malformed result") from e


async def stream_cell_run(request: CellRunRequest) -> AsyncIterator[dict[str, Any]]:
    """Run one report's cells, streamed event by event: in-process in local
    mode, else NDJSON POST to the execution host's `/cells/run` route."""
    if settings.is_local:
        try:
            async with contextlib.aclosing(
                run_cells(
                    LocalExecutor(),
                    cells=request.cells,
                    exec_config=request.exec,
                    project=request.project,
                    workdir_readonly=request.project.live_run_id is not None,
                )
            ) as events:
                async for event in events:
                    yield event
        except ExecutorError as e:
            # Mirrors the agent service's /cells/run mapping: admission
            # exhaustion or a VM that failed to start is a retryable service
            # condition, not a run bug.
            raise ExecutionHostError(503, e.detail) from e
        return
    try:
        async with (
            httpx.AsyncClient(timeout=_TIMEOUT) as client,
            client.stream(
                "POST", _url("/cells/run"), json=request.model_dump(mode="json")
            ) as response,
        ):
            if response.status_code >= HTTPStatus.BAD_REQUEST:
                await response.aread()
                raise ExecutionHostError(
                    502, f"Execution host error: {response.text[:500]}"
                )
            async for line in response.aiter_lines():
                if line:
                    yield json.loads(line)
    except httpx.ConnectError as e:
        raise ExecutionHostError(503, "Execution host is unreachable") from e
    except httpx.TimeoutException as e:
        raise ExecutionHostError(504, "Execution host request timed out") from e
    except httpx.TransportError as e:
        raise ExecutionHostError(502, "Execution host connection dropped") from e
    except json.JSONDecodeError as e:
        raise ExecutionHostError(502, "Execution host sent a malformed line") from e
