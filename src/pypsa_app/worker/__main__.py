"""The server-mode worker service: ``python -m pypsa_app.worker``.

Needs the database (``DATABASE_URL``) and nothing from the api. Registers as an
instance serving the kinds with a cap above 0, heartbeats on its own task, and
runs the worker loop until SIGTERM or SIGINT asks it to stop.
"""

import asyncio
import contextlib
import logging
import signal
import sys
from functools import partial

from pypsa_app.backend import jobs_nudge, liveness
from pypsa_app.backend.agent.turn_job import run_turn
from pypsa_app.backend.database import get_engine, new_session
from pypsa_app.backend.jobs_nudge import build_job_nudge
from pypsa_app.backend.migrations import verify_schema
from pypsa_app.backend.observability.bootstrap import bootstrap
from pypsa_app.backend.services.agent.resume import run_delivery
from pypsa_app.backend.services.agent.turn_log import build_turn_log
from pypsa_app.backend.services.reports.cell_job import run_cell_run
from pypsa_app.backend.services.runs.backend_sync import load_configured_backends
from pypsa_app.backend.settings import settings
from pypsa_app.worker.loop import Worker
from runner.calls.runtime import CallSurface
from runner.errors import TransportError
from runner.exechost.client import ExecHostClient

logger = logging.getLogger(__name__)


def _sync_backends() -> None:
    if settings.runs_enabled:
        with new_session() as db:
            load_configured_backends(db)


async def _exec_surface() -> tuple[ExecHostClient | None, CallSurface | None]:
    """The exec-host client and its call surface, both `None` when exec is off."""
    if not settings.exec_active:
        return None, None
    if settings.exec_host_url is None or settings.exec_host_secret is None:
        msg = "EXEC_RUNTIME is active but EXEC_HOST_URL or EXEC_HOST_SECRET is unset"
        raise RuntimeError(msg)
    client = ExecHostClient(settings.exec_host_url, settings.exec_host_secret)
    try:
        await client.start()
    except TransportError:
        logger.warning("exec host not reachable yet", exc_info=True)
    return client, CallSurface(executor=client, envs=client)


async def serve() -> None:
    """Register, run the worker loop to a stop, then deregister."""
    log = build_turn_log(settings)
    nudge = build_job_nudge(settings)
    jobs_nudge.install(nudge)
    client, surface = await _exec_surface()
    caps = settings.worker_caps
    await asyncio.to_thread(_sync_backends)
    worker = Worker(
        kinds=frozenset(settings.worker_kind_set),
        caps=caps,
        tick_interval=settings.run_sync_interval,
        reconcile=settings.runs_enabled,
        runners={
            "turn": partial(run_turn, log=log, exec=surface),
            "cell_run": partial(run_cell_run, exec=surface),
            "delivery": run_delivery,
        },
        nudge=nudge,
    )
    liveness.register(sorted(worker.kinds))
    heartbeat = asyncio.create_task(liveness.run_heartbeat_loop())
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, worker.request_stop)
    logger.info(
        "Worker serving %s, caps %s",
        ",".join(sorted(worker.kinds)),
        caps,
    )
    try:
        await worker.run()
    finally:
        heartbeat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await heartbeat
        try:
            liveness.deregister()
        except Exception:
            logger.warning(
                "Instance deregister failed",
                exc_info=True,
                extra={"instance_id": str(liveness.current_instance_id())},
            )
        if client is not None:
            await client.stop()
        await nudge.aclose()
        await log.aclose()
        get_engine().dispose()
        logger.info("Worker stopped")


def main() -> int:
    bootstrap(settings)
    if "database_url" not in settings.model_fields_set:
        logger.error("DATABASE_URL is required, the worker has no api to ask")
        return 2
    # The api migrates; a worker that boots first or against another build stops here.
    verify_schema(get_engine())
    asyncio.run(serve())
    return 0


if __name__ == "__main__":
    sys.exit(main())
