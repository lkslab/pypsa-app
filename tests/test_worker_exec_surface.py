"""The worker holds an exec-host call surface only when exec is on and configured."""

from types import SimpleNamespace

import pytest

from pypsa_app.worker import __main__ as worker_main
from runner.errors import TransportError
from runner.exechost.client import ExecHostClient

URL = "http://exec-host:8000"
SECRET = "s3cret-s3cret-s3cret"


def _settings(
    monkeypatch: pytest.MonkeyPatch,
    *,
    active: bool,
    url: str | None = URL,
    secret: str | None = SECRET,
) -> None:
    monkeypatch.setattr(
        worker_main,
        "settings",
        SimpleNamespace(
            exec_active=active, exec_host_url=url, exec_host_secret=secret
        ),
    )


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[ExecHostClient]:
    calls: list[ExecHostClient] = []

    async def start(self: ExecHostClient) -> None:
        calls.append(self)

    monkeypatch.setattr(ExecHostClient, "start", start)
    return calls


@pytest.mark.parametrize(
    ("active", "url", "secret"),
    [(False, URL, SECRET), (True, None, SECRET), (True, URL, None)],
)
async def test_no_surface_unless_exec_is_active_and_configured(
    monkeypatch: pytest.MonkeyPatch,
    started: list[ExecHostClient],
    *,
    active: bool,
    url: str | None,
    secret: str | None,
) -> None:
    _settings(monkeypatch, active=active, url=url, secret=secret)

    assert await worker_main._exec_surface() == (None, None)
    assert started == []


async def test_surface_runs_through_the_started_client(
    monkeypatch: pytest.MonkeyPatch, started: list[ExecHostClient]
) -> None:
    _settings(monkeypatch, active=True)

    client, surface = await worker_main._exec_surface()

    assert client is not None
    assert surface is not None
    assert surface.executor is client
    assert surface.envs is client
    assert started == [client]
    await client.stop()


async def test_an_unreachable_exec_host_warns_and_still_hands_the_surface_out(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def refuse(self: ExecHostClient) -> None:
        msg = "connection refused"
        raise TransportError(msg)

    monkeypatch.setattr(ExecHostClient, "start", refuse)
    _settings(monkeypatch, active=True)

    client, surface = await worker_main._exec_surface()

    assert client is not None
    assert surface is not None
    assert "exec host not reachable yet" in caplog.text
    await client.stop()
