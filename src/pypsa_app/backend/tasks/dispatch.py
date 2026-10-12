"""Submitting background flows and answering status polls.

The app DB records only who queued which task (`TaskOwner`). State, result,
and error are read live from Prefect by flow-run id. The public
task_id is the Prefect flow-run UUID as a string.
"""

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
from prefect.client.orchestration import get_client
from prefect.client.schemas.filters import FlowRunFilter, FlowRunFilterId
from prefect.client.schemas.objects import FlowRun, State, StateType
from prefect.deployments.flow_runs import arun_deployment
from prefect.exceptions import ObjectNotFound
from prefect.flows import Flow
from sqlalchemy import delete
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from pypsa_app.backend.errors import TaskBackendUnavailableError
from pypsa_app.backend.models import TaskOwner, User
from pypsa_app.backend.schemas.task import (
    TaskQueuedResponse,
    TaskState,
    TaskStatusResponse,
)
from pypsa_app.backend.settings import API_V1_PREFIX

logger = logging.getLogger(__name__)

# The shared deployment names, defined here (a leaf module) rather than in
# `serving.py`, which imports `tasks.flows` and would otherwise cycle back
# through `turn_spec.py` via `monitors.py`.
DEPLOYMENT_NAME = "pypsa-app"
RUN_DEPLOYMENT_NAME = "pypsa-app-runs"

# How long a task's result stays readable to its owner. Past it the row has
# nothing left to protect.
OWNERSHIP_RETENTION = timedelta(seconds=86400)

# read_flow_runs is capped by the server's own default page limit. Mirrors
# services.agent.monitors's own batching for the same reason.
_FLOW_RUN_QUERY_BATCH = 200


def _record_owner(db: Session, task_id: str, user_id: UUID, label: str) -> None:
    """Persist who may read this task's result, and drop rows past the TTL.

    Committed before the caller gets the id back, since the client may poll the
    moment it does.
    """
    db.add(TaskOwner(task_id=task_id, user_id=user_id, label=label[:255]))
    # Naive UTC: the column is TIMESTAMP WITHOUT TIME ZONE, as every other
    # created_at here is, so an aware bound would be compared in server time.
    cutoff = datetime.now(UTC).replace(tzinfo=None) - OWNERSHIP_RETENTION
    db.execute(delete(TaskOwner).where(TaskOwner.created_at < cutoff))
    db.commit()


async def queue_flow(
    flow: Flow[Any, Any],
    *,
    idempotency_key: str | None,
    tags: Sequence[str] = (),
    **kwargs: object,
) -> FlowRun:
    """Submit ``flow`` with ``kwargs`` as its parameters and return the flow run.

    Records no owner, for work nobody polls by id. A repeated
    ``idempotency_key`` hands back the flow run the first submission made,
    whatever state it has since reached.
    """
    try:
        return await arun_deployment(
            f"{flow.name}/{DEPLOYMENT_NAME}",
            parameters=dict(kwargs),
            tags=list(tags),
            idempotency_key=idempotency_key,
            timeout=0,
        )
    except (ObjectNotFound, httpx.ConnectError) as e:
        # Two startup windows, both retryable rather than a 500: the serve loop
        # registers its deployments asynchronously (no deployment yet), and in
        # local mode the ephemeral Prefect API comes up behind the HTTP server
        # (nothing listening yet).
        msg = "Task backend is starting up, retry shortly"
        raise TaskBackendUnavailableError(msg) from e


async def queue_task(
    flow: Flow[Any, Any],
    *,
    owner: User,
    db: Session,
    label: str,
    tags: Sequence[str] = (),
    **kwargs: object,
) -> TaskQueuedResponse:
    """Submit ``flow`` for ``owner`` and return the standard queued response.

    ``label`` names the task for the owner (e.g. in a task listing) and is
    never passed to the flow itself. ``tags`` ride the flow run itself, so a
    status poll that has no task id to hand (workflow-clone status) can find
    the latest matching run instead.
    """
    flow_run = await queue_flow(flow, idempotency_key=None, tags=tags, **kwargs)
    task_id = str(flow_run.id)
    await run_in_threadpool(_record_owner, db, task_id, owner.id, label)
    logger.debug("Queued flow run", extra={"flow_name": flow.name, "task_id": task_id})

    return TaskQueuedResponse(
        task_id=task_id,
        status_url=f"{API_V1_PREFIX}/tasks/status/{task_id}",
    )


async def get_task_status_response(task_id: str) -> TaskStatusResponse:
    """Read the flow run behind ``task_id`` and map it to the public envelope."""
    async with get_client() as client:
        try:
            flow_run = await client.read_flow_run(UUID(task_id))
        except ObjectNotFound:
            # Submitted-but-not-yet-visible and long-vacuumed ids look the
            # same from here, and polling on is right for both.
            return TaskStatusResponse(
                task_id=task_id,
                state="PENDING",
                message="Task is waiting to be executed",
            )
    return await status_from_flow_run(task_id, flow_run)


async def status_from_flow_run(task_id: str, flow_run: FlowRun) -> TaskStatusResponse:
    """Map one Prefect flow run onto the public task-status contract."""
    state = flow_run.state
    if state is None:
        return TaskStatusResponse(
            task_id=task_id, state="PENDING", message="Task is waiting to be executed"
        )

    match state.type:
        case StateType.COMPLETED:
            return await _completed_response(task_id, state)
        case StateType.FAILED | StateType.CRASHED:
            # Flows catch their own exceptions into an error result, so a
            # FAILED run is infrastructure-level and its message carries no
            # application internals. The exception is `convert_network_flow`,
            # which raises on an error result so the queueing side sees it.
            return TaskStatusResponse(
                task_id=task_id,
                state="FAILURE",
                error=state.message or "Task failed unexpectedly",
            )
        case StateType.CANCELLING | StateType.CANCELLED:
            return TaskStatusResponse(
                task_id=task_id, state="REVOKED", error="Task was cancelled"
            )
        case StateType.RUNNING:
            return TaskStatusResponse(
                task_id=task_id, state="PROGRESS", message="Processing..."
            )
        case _:  # SCHEDULED, PENDING, PAUSED
            return TaskStatusResponse(
                task_id=task_id,
                state="PENDING",
                message="Task is waiting to be executed",
            )


def task_state_from_flow_run(flow_run: FlowRun) -> TaskState:
    """Sync mapping of ``flow_run.state.type`` onto the public task-state
    vocabulary, reading no result.

    Mirrors ``status_from_flow_run``'s vocabulary, but a listing cannot afford
    that function's own Prefect result read per row, so this is the one
    mapping the task listing uses instead.
    """
    state = flow_run.state
    if state is None:
        return "PENDING"
    match state.type:
        case StateType.COMPLETED:
            return "SUCCESS"
        case StateType.FAILED | StateType.CRASHED:
            return "FAILURE"
        case StateType.CANCELLING | StateType.CANCELLED:
            return "REVOKED"
        case StateType.RUNNING:
            return "PROGRESS"
        case _:  # SCHEDULED, PENDING, PAUSED
            return "PENDING"


async def read_flow_runs_by_ids(ids: Sequence[UUID]) -> dict[UUID, FlowRun]:
    """Every id's flow run, batched under the server's page cap.

    Mirrors ``services.agent.monitors._read_flow_runs``.
    """
    by_id: dict[UUID, FlowRun] = {}
    async with get_client() as client:
        for start in range(0, len(ids), _FLOW_RUN_QUERY_BATCH):
            batch = list(ids[start : start + _FLOW_RUN_QUERY_BATCH])
            flow_runs = await client.read_flow_runs(
                flow_run_filter=FlowRunFilter(id=FlowRunFilterId(any_=batch)),
                limit=len(batch),
            )
            by_id.update({flow_run.id: flow_run for flow_run in flow_runs})
    return by_id


async def _completed_response(task_id: str, state: State[Any]) -> TaskStatusResponse:
    """Fetch the persisted result. A lost result degrades rather than 500s."""
    try:
        result = await state.aresult(raise_on_failure=False)
    except Exception:
        logger.exception("Could not read result for task %s", task_id)
        return TaskStatusResponse(
            task_id=task_id,
            state="FAILURE",
            error="Task result is no longer available",
        )
    return TaskStatusResponse(task_id=task_id, state="SUCCESS", result=result)
