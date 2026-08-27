"""The queue the app runs on when no Redis is configured.

It stands in for Celery closely enough that call sites cannot tell, which is
exactly why it needs testing: nothing else would notice it drifting.
"""

import logging
import time
from typing import Any

import pytest

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.tasks import queue
from pypsa_app.backend.tasks.queue import InMemoryAsyncResult, InMemoryTaskQueue


@pytest.fixture(autouse=True)
def _clean_registry() -> None:
    queue._tasks.clear()
    yield
    queue._tasks.clear()


def wait_for(result: InMemoryAsyncResult, timeout: float = 5.0) -> str:
    """Block until the task leaves PENDING, or give up."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result.state not in ("PENDING", "PROGRESS"):
            return result.state
        time.sleep(0.01)
    return result.state


def test_local_mode_selects_the_in_memory_queue_without_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Local mode picks the in-memory queue as a plain choice, not a fallback."""
    monkeypatch.setattr(settings_module.settings, "mode", "local")
    queue._backend.cache_clear()
    try:
        with caplog.at_level(logging.WARNING, logger=queue.logger.name):
            backend = queue._backend()
        assert isinstance(backend, InMemoryTaskQueue)
        assert caplog.records == []
    finally:
        queue._backend.cache_clear()


def test_a_queued_task_runs_and_reports_its_result() -> None:
    app = InMemoryTaskQueue()

    @app.task(name="tasks.add")
    def add(a: int, b: int) -> int:
        return a + b

    result = add.apply_async(args=(2, 3))

    assert wait_for(result) == "SUCCESS"
    assert result.result == 5


def test_a_failing_task_records_the_failure_and_no_result() -> None:
    app = InMemoryTaskQueue()

    @app.task(name="tasks.boom")
    def boom() -> None:
        msg = "nope"
        raise RuntimeError(msg)

    result = boom.apply_async()

    assert wait_for(result) == "FAILURE"
    assert result.result is None
    assert "nope" in result.info


def test_a_bound_task_gets_its_id_and_can_report_progress() -> None:
    app = InMemoryTaskQueue()
    seen: dict[str, Any] = {}

    @app.task(bind=True, name="tasks.bound")
    def bound(self: Any, value: int) -> int:
        seen["task_id"] = self.request.id
        self.update_state(state="PROGRESS", meta={"status": "halfway"})
        return value

    result = bound.apply_async(kwargs={"value": 7})

    assert wait_for(result) == "SUCCESS"
    assert seen["task_id"] == result.id


def test_the_name_celery_would_have_set_is_present() -> None:
    app = InMemoryTaskQueue()

    @app.task(name="tasks.named")
    def named() -> None:
        return None

    @app.task()
    def unnamed() -> None:
        return None

    assert named.name == "tasks.named"
    assert unnamed.name == "unnamed"


def test_an_unknown_task_id_reads_as_pending() -> None:
    """Celery answers the same way, so a poll for a lost id does not crash."""
    result = InMemoryAsyncResult("no-such-task")

    assert result.state == "PENDING"
    assert result.result is None
    assert result.info is None


def test_a_pruned_task_does_not_crash_the_run_that_owns_it() -> None:
    """The prune can drop a record while its task is still running."""
    queue._update_task("vanished", state="SUCCESS", result=1)

    assert "vanished" not in queue._tasks


def test_finished_tasks_older_than_the_retention_window_are_dropped() -> None:
    from datetime import UTC, datetime  # noqa: PLC0415

    queue._tasks["ancient"] = {
        "state": "SUCCESS",
        "created_at": datetime.now(UTC) - queue._RETENTION * 2,
    }

    queue._register_pending()

    assert "ancient" not in queue._tasks
