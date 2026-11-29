"""Retention and app-deletion sweep over the span store."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

import httpx

from testbench.client import AppError

if TYPE_CHECKING:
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


async def sweep_forever(
    store: SpanStore, client: AppClient, config: BenchConfig
) -> None:
    """Run the sweep now and every `sweep_interval_s`, surviving errors."""
    while True:
        try:
            await run_once(store, client, config)
        except Exception:
            logger.exception("sweep failed")
        await asyncio.sleep(config.sweep_interval_s)
