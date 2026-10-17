"""Server-mode entrypoint that serves the run flows.

Run as ``python -m pypsa_app.worker``. Unlike local mode there is no ephemeral
API here. A Prefect server container owns the database, and this process waits
for it before it starts polling for flow runs.
"""

import asyncio
import logging
import os
import time

import httpx
from prefect import aserve

from pypsa_app.backend.observability.bootstrap import bootstrap
from pypsa_app.backend.settings import settings
from pypsa_app.backend.tasks.serving import run_deployments

logger = logging.getLogger(__name__)

API_URL_ENV_VAR = "PREFECT_API_URL"
HEALTH_TIMEOUT = 120.0
HEALTH_POLL_INTERVAL = 2.0


def _health_url(api_url: str) -> str:
    return f"{api_url.rstrip('/')}/health"


def wait_for_api(timeout: float = HEALTH_TIMEOUT) -> None:
    """Block until the Prefect API answers, or raise once ``timeout`` is spent.

    Serving against an API that is not up yet fails in ways that read like a
    configuration error, so the wait is explicit and the giving up is loud.
    """
    api_url = os.environ.get(API_URL_ENV_VAR)
    if not api_url:
        msg = f"{API_URL_ENV_VAR} is not set; the worker needs a Prefect server"
        raise RuntimeError(msg)

    url = _health_url(api_url)
    deadline = time.monotonic() + timeout
    last_error: str = "no response"
    while time.monotonic() < deadline:
        try:
            response = httpx.get(url, timeout=5.0)
        except httpx.HTTPError as exc:
            last_error = f"{type(exc).__name__}: {exc}"
        else:
            if response.is_success:
                logger.info("Prefect API ready at %s", api_url)
                return
            last_error = f"HTTP {response.status_code}"
        logger.info("Waiting for Prefect API at %s (%s)", url, last_error)
        time.sleep(HEALTH_POLL_INTERVAL)

    msg = (
        f"Prefect API at {url} not ready after {timeout:.0f}s (last: {last_error}). "
        "Is the Prefect server running and reachable?"
    )
    raise RuntimeError(msg)


def main() -> None:
    """Wait for the Prefect API, then serve the run flows."""
    bootstrap(settings)
    wait_for_api()
    run_limit = settings.run_concurrency
    logger.info("Serving run flows, concurrency %d", run_limit)
    asyncio.run(_serve_runs(run_limit))


async def _serve_runs(run_limit: int) -> None:
    await aserve(*run_deployments(), limit=run_limit, print_starting_message=False)


if __name__ == "__main__":
    main()
