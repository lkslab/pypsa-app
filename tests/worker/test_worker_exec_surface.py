"""The worker holds an exec-host call surface only when exec is on and configured."""

import pytest
from sqlalchemy.orm import Session

from pypsa_app.worker import __main__ as worker_main
from runner.errors import TransportError
from runner.exechost.client import ExecHostClient
from tests.support.settings import settings_override

URL = "http://exec-host:8000"
SECRET = "s3cret-s3cret-s3cret"


def _settings(
    *,
    active: bool,
    url: str | None = URL,
    secret: str | None = SECRET,
) -> None:
    settings_override(
        mode="server",
        database_url="sqlite:///worker.db",
        exec_runtime="unsafe-process" if active else "disabled",
        exec_host_url=url,
        exec_host_secret=secret,
    )


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[ExecHostClient]:
    calls: list[ExecHostClient] = []

    async def start(self: ExecHostClient) -> None:
        calls.append(self)

    monkeypatch.setattr(ExecHostClient, "start", start)
    return calls


async def test_no_surface_when_exec_is_inactive(
    started: list[ExecHostClient],
) -> None:
    _settings(active=False)

    assert await worker_main._exec_surface() == (None, None)
    assert started == []


@pytest.mark.parametrize(
    ("url", "secret"),
    [(None, SECRET), (URL, None)],
)
async def test_active_exec_without_its_host_settings_refuses_to_boot(
    started: list[ExecHostClient],
    *,
    url: str | None,
    secret: str | None,
) -> None:
    _settings(active=True, url=url, secret=secret)

    with pytest.raises(RuntimeError, match="EXEC_HOST_URL or EXEC_HOST_SECRET"):
        await worker_main._exec_surface()
    assert started == []


async def test_surface_runs_through_the_started_client(
    started: list[ExecHostClient],
) -> None:
    _settings(active=True)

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
    _settings(active=True)

    client, surface = await worker_main._exec_surface()

    assert client is not None
    assert surface is not None
    assert "exec host not reachable yet" in caplog.text
    await client.stop()


async def test_the_surface_client_expects_the_configured_runtime(
    started: list[ExecHostClient],
) -> None:
    settings_override(
        mode="server",
        database_url="sqlite:///worker.db",
        exec_runtime="microvm",
        exec_host_url=URL,
        exec_host_secret=SECRET,
    )

    client, _surface = await worker_main._exec_surface()

    assert client is not None
    assert started == [client]
    assert client._expected_runtime == "microvm"
    await client.stop()


# Installed in local mode only to keep the sqlite leg, the test then switches to server.
@pytest.mark.parametrize("settings_overrides", [{"mode": "local"}])
def test_main_refuses_to_start_on_server_mode_with_sqlite(db: Session) -> None:
    url = db.get_bind().engine.url.render_as_string(hide_password=False)
    settings_override(mode="server", database_url=url)

    with pytest.raises(RuntimeError, match="postgresql URL"):
        worker_main.main()
