"""Settings changes reach other processes: the nudge, the periodic reload, the boot
install and the worker path."""

import asyncio
import contextlib
import json
import os
from collections.abc import AsyncIterator

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend import jobs_nudge
from pypsa_app.backend.database import new_session
from pypsa_app.backend.jobs_nudge import JobNudge, MemoryJobNudge, RedisJobNudge
from pypsa_app.backend.main import create_app
from pypsa_app.backend.models import RuntimeSetting
from pypsa_app.backend.services import runtime_settings
from pypsa_app.backend.services.llm import connection as llm
from pypsa_app.backend.settings import JOB_KINDS, settings
from tests.support.waiting import async_wait_for


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {"mode": "server", "ratelimit_enabled": False}


@pytest.fixture(
    params=[
        pytest.param("memory", id="memory"),
        pytest.param(
            "redis",
            id="redis",
            marks=pytest.mark.skipif(
                not os.environ.get("TEST_REDIS_URL"), reason="TEST_REDIS_URL not set"
            ),
        ),
    ]
)
async def nudge(request: pytest.FixtureRequest) -> AsyncIterator[JobNudge]:
    instance: JobNudge
    if request.param == "redis":
        instance = RedisJobNudge(os.environ["TEST_REDIS_URL"])
        await instance.wait(0.3, JOB_KINDS)  # starts the subscription
    else:
        instance = MemoryJobNudge()
    yield instance
    await instance.aclose()


def _store_behind_the_back(name: str, value: object) -> None:
    """Write a row as another process would, without touching this one's model."""
    with new_session() as other:
        other.merge(RuntimeSetting(key=name, value=json.dumps(value), updated_by="x"))
        other.commit()


@contextlib.asynccontextmanager
async def _watching(nudge: JobNudge, interval: float):
    task = asyncio.create_task(runtime_settings.watch(nudge, interval))
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def _until(predicate, message: str) -> None:
    await async_wait_for(
        lambda: True if predicate() else None,
        timeout=10,
        interval=0.02,
        message=message,
    )


async def test_a_nudge_makes_watch_install_the_new_live_value(
    db: Session, nudge: JobNudge
) -> None:
    async with _watching(nudge, 60.0):
        _store_behind_the_back("files_inline_fetch_mib", 77)
        assert settings.files_inline_fetch_mib != 77

        nudge.publish_settings()

        await _until(
            lambda: settings.files_inline_fetch_mib == 77, "the nudge never reloaded"
        )


async def test_the_interval_reload_picks_up_a_change_without_a_nudge(
    db: Session,
) -> None:
    async with _watching(MemoryJobNudge(), 0.1):
        _store_behind_the_back("files_inline_fetch_mib", 78)

        await _until(
            lambda: settings.files_inline_fetch_mib == 78, "the interval never reloaded"
        )


async def test_a_failing_reload_keeps_the_old_model_and_the_loop_alive(
    db: Session, caplog: pytest.LogCaptureFixture
) -> None:
    before = settings.files_inline_fetch_mib
    _store_behind_the_back("files_inline_fetch_mib", -1)
    async with _watching(MemoryJobNudge(), 0.05):
        await _until(
            lambda: bool(caplog.records), "the loop never tried the bad override"
        )
        assert settings.files_inline_fetch_mib == before

        _store_behind_the_back("files_inline_fetch_mib", 79)

        await _until(
            lambda: settings.files_inline_fetch_mib == 79,
            "the loop stopped after a failure",
        )


async def test_a_worker_turn_reads_the_changed_base_url_after_the_nudge(
    db: Session,
) -> None:
    nudge = MemoryJobNudge()
    async with _watching(nudge, 60.0):
        _store_behind_the_back("agent_llm_base_url", "http://llm.example/v1")

        nudge.publish_settings()

        def resolved() -> bool:
            with new_session() as turn_db:
                conn = llm.resolve_connection(turn_db)
            return conn is not None and conn.base_url == "http://llm.example/v1"

        await _until(resolved, "the turn never saw the new base url")


def test_write_publishes_the_settings_nudge(db: Session) -> None:
    class Recorder(MemoryJobNudge):
        published = 0

        def publish_settings(self) -> None:
            self.published += 1
            super().publish_settings()

    recorder = Recorder()
    jobs_nudge.install(recorder)

    runtime_settings.write(db, {"files_inline_fetch_mib": 55}, actor="t")

    assert recorder.published == 1


def test_create_app_installs_a_stored_restart_override_at_boot(db: Session) -> None:
    _store_behind_the_back("cors_origins", "https://stored.example")

    create_app()

    assert settings.cors_origins == "https://stored.example"
