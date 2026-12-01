"""Retention and app-deletion sweep over the span store."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

import httpx

from testbench.client import AppError

if TYPE_CHECKING:
    from testbench.batches import BatchStore
    from testbench.client import AppClient
    from testbench.config import BenchConfig
    from testbench.store import SpanStore

logger = logging.getLogger(__name__)

_DAY_NS = 86_400 * 10**9


async def run_once(store: SpanStore, client: AppClient, config: BenchConfig) -> None:
    """Apply retention, then delete sessions the app no longer lists."""
    if config.retention_days is not None:
        cutoff_ns = time.time_ns() - config.retention_days * _DAY_NS
        removed = await asyncio.to_thread(store.delete_older_than, cutoff_ns)
        if removed:
            logger.info("sweep: retention removed %d session(s)", len(removed))

    if config.app_service_name is None:
        return
    # Read the store before the app: a session found here already existed when
    # the app was listed, so one created mid-sweep is never taken for deleted.
    ours = await asyncio.to_thread(
        store.session_ids_for_service, config.app_service_name
    )
    try:
        rows = await client.admin_sessions()
    except (AppError, httpx.HTTPError):
        logger.exception("sweep: admin session list failed, deleting nothing")
        return
    if rows is None:
        logger.warning("sweep: app account has no admin rights, deleting nothing")
        return
    listed = {str(row["id"]) for row in rows}
    gone = [session_id for session_id in ours if session_id not in listed]
    if gone:
        await asyncio.to_thread(store.delete_sessions, gone)
        logger.info("sweep: removed %d session(s) deleted in the app", len(gone))


async def run_evals_once(
    batches: BatchStore,
    client: AppClient,
    config: BenchConfig,
    *,
    now: datetime | None = None,
) -> None:
    """Delete the project and session of each expired eval interview.

    Rows are found by the `interviews` table alone, never by name. A project
    named by the batch's `--project-id` is the operator's and is never deleted. A failed
    row is logged and tried again next sweep.
    """
    if config.retention_days is None:
        return
    try:
        if not await client.has_admin():
            logger.warning("sweep: no admin rights, deleting no eval interviews")
            return
    except (AppError, httpx.HTTPError):
        logger.exception("sweep: admin probe failed, deleting no eval interviews")
        return
    cutoff = (now or datetime.now(UTC)) - timedelta(days=config.retention_days)
    expired = await asyncio.to_thread(batches.expired_interviews, cutoff)
    supplied: dict[str, bool] = {}
    for row in expired:
        if row.batch not in supplied:
            batch_row = await asyncio.to_thread(batches.batch_row, row.batch)
            manifest = batch_row.manifest if batch_row else None
            supplied[row.batch] = bool(manifest and manifest.args.get("project_id"))
        try:
            if row.session_id is not None:
                await client.admin_delete_session(row.session_id)
            if row.project_id is not None and not supplied[row.batch]:
                await client.delete_project(row.project_id)
        except (AppError, httpx.HTTPError):
            logger.exception(
                "sweep: deleting %s/%s failed, retrying next sweep",
                row.batch,
                row.interview,
            )
            continue
        await asyncio.to_thread(
            batches.mark_deleted, row.batch, row.interview, datetime.now(UTC)
        )
    if expired:
        logger.info("sweep: processed %d expired eval interview(s)", len(expired))


async def sweep_forever(
    store: SpanStore,
    client: AppClient,
    config: BenchConfig,
    batches: BatchStore | None = None,
) -> None:
    """Run the sweep now and every `sweep_interval_s`, surviving errors."""
    while True:
        try:
            await run_once(store, client, config)
        except Exception:
            logger.exception("sweep failed")
        if batches is not None:
            try:
                await run_evals_once(batches, client, config)
            except Exception:
                logger.exception("eval sweep failed")
        await asyncio.sleep(config.sweep_interval_s)
