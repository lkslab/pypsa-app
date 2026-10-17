"""The local-mode agent: one supervised subprocess serving over a Unix socket.

Local mode runs the same agent app server mode deploys as a container, as a
child of the api. A watchdog in the child (`AGENT_PARENT_PID`) ends it if the
api dies without running `stop`.
"""

import asyncio
import contextlib
import logging
import os
import shutil
import signal
import sys
import tempfile
from pathlib import Path

import httpx
from starlette.applications import Starlette

from pypsa_app.backend.process.command import spawn_service
from pypsa_app.backend.services.agent import endpoint

logger = logging.getLogger(__name__)

_READY_TIMEOUT = 30.0
_READY_POLL = 0.1
_STOP_TIMEOUT = 10.0
_BACKOFF_START = 1.0
_BACKOFF_CAP = 30.0
_HEALTHY_LIFETIME = 30.0


class LocalAgentProcess:
    """Spawns, supervises and stops the local agent subprocess."""

    def __init__(self) -> None:
        self._dir: Path | None = None
        self._sock: str | None = None
        self._proc: asyncio.subprocess.Process | None = None
        self._supervisor: asyncio.Task[None] | None = None

    async def _spawn(self) -> asyncio.subprocess.Process:
        assert self._sock is not None  # noqa: S101 set by start()
        return await spawn_service(
            [
                sys.executable,
                "-m",
                "uvicorn",
                "agent.main:app",
                "--uds",
                self._sock,
                "--no-access-log",
            ],
            env={
                # Local mode pins the in-process runtime; there is no exec host.
                "AGENT_EXEC_RUNTIME": "unsafe-process",
                "AGENT_PARENT_PID": str(os.getpid()),
                # Inside _STOP_TIMEOUT, or the SIGKILL lands mid-drain. Mostly
                # adds shutdown time here, but it lets a final push land.
                "AGENT_DRAIN_GRACE": str(_STOP_TIMEOUT - 3),
            },
        )

    async def _wait_ready(self, timeout: float) -> None:  # noqa: ASYNC109 a deadline, not a context manager
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            try:
                async with endpoint.agent_client(httpx.Timeout(2.0)) as client:
                    if (await client.get("/health")).is_success:
                        return
            except Exception:
                logger.debug("local agent not ready yet", exc_info=True)
            await asyncio.sleep(_READY_POLL)
        msg = f"local agent not healthy after {timeout:g}s"
        raise TimeoutError(msg)

    async def start(self) -> None:
        self._dir = Path(tempfile.mkdtemp(prefix="pypsa-app-agent-"))
        sock = str(self._dir / "agent.sock")
        self._sock = sock
        endpoint.configure("http://agent", lambda: httpx.AsyncHTTPTransport(uds=sock))
        try:
            self._proc = await self._spawn()
        except BaseException:
            await self.stop()
            raise
        self._supervisor = asyncio.create_task(self._supervise())
        try:
            await self._wait_ready(_READY_TIMEOUT)
        except TimeoutError:
            logger.warning(
                "Local agent did not become healthy in %ss, turns will answer 503",
                _READY_TIMEOUT,
                exc_info=True,
            )

    async def _supervise(self) -> None:
        backoff = _BACKOFF_START
        while True:
            proc = self._proc
            assert proc is not None  # noqa: S101 set before the supervisor starts
            started = asyncio.get_running_loop().time()
            returncode = await proc.wait()
            # A child that lived a while was healthy, so reset the backoff.
            if asyncio.get_running_loop().time() - started > _HEALTHY_LIFETIME:
                backoff = _BACKOFF_START
            logger.warning(
                "Local agent exited, respawning",
                extra={"returncode": returncode, "backoff": backoff},
            )
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, _BACKOFF_CAP)
            try:
                self._proc = await self._spawn()
            except Exception:  # fault isolation: the supervisor must keep retrying
                logger.warning(
                    "Local agent respawn failed",
                    extra={"backoff": backoff},
                    exc_info=True,
                )
                # The loop retries after the next backoff.

    async def stop(self) -> None:
        if self._supervisor is not None:
            self._supervisor.cancel()
            try:
                await self._supervisor
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.warning("Local agent supervisor had died", exc_info=True)
            self._supervisor = None
        proc = self._proc
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.send_signal(signal.SIGTERM)
            try:
                await asyncio.wait_for(proc.wait(), _STOP_TIMEOUT)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    proc.kill()
                await proc.wait()
        self._proc = None
        endpoint.reset()
        if self._dir is not None:
            shutil.rmtree(self._dir, ignore_errors=True)
            self._dir = None


async def start_local_agent(app: Starlette) -> None:
    """Spawn the local agent and keep it on `app.state.local_agent`."""
    agent = LocalAgentProcess()
    app.state.local_agent = agent
    await agent.start()


async def stop_local_agent(app: Starlette) -> None:
    """Stop the agent `start_local_agent` spawned, if any."""
    agent: LocalAgentProcess | None = getattr(app.state, "local_agent", None)
    if agent is not None:
        await agent.stop()
        app.state.local_agent = None


__all__ = ["LocalAgentProcess", "start_local_agent", "stop_local_agent"]
