"""The real local agent subprocess: spawn, health over the socket, respawn, stop."""

import asyncio
import os
from collections.abc import Awaitable, Callable
from pathlib import Path

import httpx
import pytest

from pypsa_app.backend.services.agent import endpoint
from pypsa_app.backend.services.agent.local_process import LocalAgentProcess
from pypsa_app.backend.services.runs.spawners import (
    SpawnerMismatchError,
    verify_agent_runtime,
)
from pypsa_app.backend.settings import Settings

pytestmark = pytest.mark.xdist_group("agent-subprocess")


async def _until(check: Callable[[], Awaitable[bool] | bool], timeout: float) -> None:  # noqa: ASYNC109
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        result = check()
        if (await result) if isinstance(result, Awaitable) else result:
            return
        if asyncio.get_running_loop().time() > deadline:
            pytest.fail("condition not met in time")
        await asyncio.sleep(0.1)


async def _health() -> dict[str, object]:
    async with endpoint.agent_client(httpx.Timeout(2.0)) as client:
        response = await client.get("/health")
    response.raise_for_status()
    return response.json()


async def _healthy() -> bool:
    try:
        return (await _health())["status"] == "ok"
    except (httpx.HTTPError, KeyError):
        return False


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_lifecycle_spawn_respawn_stop() -> None:
    agent = LocalAgentProcess()
    await agent.start()
    try:
        assert (await _health())["runtime"] == "unsafe-process"
        # Local mode's own boot check passes against the real child.
        await verify_agent_runtime(Settings(mode="local"))

        assert agent._proc is not None
        first_pid = agent._proc.pid
        sock_dir = agent._dir
        assert isinstance(sock_dir, Path)
        assert sock_dir.stat().st_mode & 0o777 == 0o700
        agent._proc.kill()

        await _until(
            lambda: (
                agent._proc is not None
                and agent._proc.pid != first_pid
                and agent._proc.returncode is None
            ),
            15,
        )
        await _until(_healthy, 30)
        second_pid = agent._proc.pid
    finally:
        await agent.stop()

    assert not _alive(second_pid)
    assert not sock_dir.exists()
    assert not endpoint.is_configured()


async def test_verify_agent_runtime_local_raises_on_mismatch(
    agent_asgi: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(mode="local")
    await verify_agent_runtime(settings)

    monkeypatch.setattr(
        Settings, "resolved_agent_exec_runtime", property(lambda _self: "disabled")
    )
    with pytest.raises(SpawnerMismatchError, match="disabled"):
        await verify_agent_runtime(settings)
