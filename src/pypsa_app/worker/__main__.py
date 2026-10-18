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

from pypsa_app.backend import liveness
from pypsa_app.backend.database import get_engine
from pypsa_app.backend.migrations import verify_schema
from pypsa_app.backend.observability.bootstrap import bootstrap
from pypsa_app.backend.services.agent import endpoint
from pypsa_app.backend.services.agent.turn_log import build_turn_log
from pypsa_app.backend.settings import settings
from pypsa_app.worker.loop import Worker

logger = logging.getLogger(__name__)


async def serve() -> None:
    """Register, run the worker loop to a stop, then deregister."""
    log = build_turn_log(settings)
    if settings.agent_service_url:
        endpoint.configure(settings.agent_service_url)
    caps = settings.worker_caps
    worker = Worker(
        kinds=frozenset(settings.worker_kind_set),
        caps=caps,
        log=log,
        tick_interval=settings.run_sync_interval,
        reconcile=settings.runs_enabled,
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
