"""Celery configuration and in-memory task queue fallback"""

import logging
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import TYPE_CHECKING, Any, Protocol, cast

from pypsa_app.backend.settings import settings

if TYPE_CHECKING:
    from celery import Celery

logger = logging.getLogger(__name__)


class AsyncResultLike(Protocol):
    """The slice of Celery's AsyncResult both queues provide."""

    id: str

    @property
    def state(self) -> str: ...

    @property
    def result(self) -> Any: ...

    @property
    def info(self) -> Any: ...


class TaskLike(Protocol):
    """A registered task: callable, named, and queueable."""

    name: str

    def __call__(self, *args: Any, **kwargs: Any) -> Any: ...

    def apply_async(
        self,
        args: tuple[Any, ...] = (),
        kwargs: dict[str, Any] | None = None,
        **options: Any,
    ) -> AsyncResultLike: ...


_tasks: dict[str, dict[str, Any]] = {}
_lock = threading.Lock()

# How long a finished task stays readable. Matches the Celery result_expires.
_RETENTION = timedelta(hours=24)


@lru_cache(maxsize=1)
def _worker_pool() -> ThreadPoolExecutor:
    """The single in-memory worker, built on the first queued task.

    Importing this module for the Celery app or a type must not leave an
    executor behind in a process that never queues anything.
    """
    return ThreadPoolExecutor(max_workers=1, thread_name_prefix="task")


class InMemoryAsyncResult:
    def __init__(self, task_id: str) -> None:
        self.id = task_id

    @property
    def state(self) -> str:
        with _lock:
            return cast("str", _tasks.get(self.id, {}).get("state", "PENDING"))

    @property
    def result(self) -> Any:
        with _lock:
            t = _tasks.get(self.id, {})
            return t.get("result") if t.get("state") == "SUCCESS" else None

    @property
    def info(self) -> Any:
        with _lock:
            t = _tasks.get(self.id, {})
            if t.get("state") == "FAILURE":
                return t.get("exception")
            if t.get("state") == "PROGRESS":
                return t.get("meta", {})
            return None


class _TaskRequest:
    """The `self.request` a bound task reads. Celery's carries far more."""

    def __init__(self, task_id: str) -> None:
        self.id = task_id


class _TaskContext:
    """The `self` a bound task receives, matching the bit of Celery's API used."""

    def __init__(self, task_id: str) -> None:
        self.request = _TaskRequest(task_id)
        self._id = task_id

    def update_state(
        self, state: str | None = None, meta: dict[str, Any] | None = None
    ) -> None:
        _update_task(self._id, state=state, meta=meta)


def _update_task(task_id: str, **fields: Any) -> None:
    """Patch a task's record, if the prune has not already dropped it."""
    with _lock:
        record = _tasks.get(task_id)
        if record is None:
            return
        record.update({k: v for k, v in fields.items() if v is not None})


def _register_pending() -> str:
    """Record a new task and drop any past the retention window."""
    task_id = str(uuid.uuid4())
    now = datetime.now(UTC)
    cutoff = now - _RETENTION
    with _lock:
        _tasks[task_id] = {"state": "PENDING", "created_at": now}
        for key, record in list(_tasks.items()):
            if record.get("created_at", cutoff) < cutoff:
                del _tasks[key]
    return task_id


def _run_task(
    task_id: str,
    func: Callable[..., Any],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    *,
    bind: bool,
) -> None:
    """Run one task and record how it ended. Never raises: nothing reads the future."""
    try:
        call_args = (_TaskContext(task_id), *args) if bind else args
        result = func(*call_args, **kwargs)
    except Exception as e:
        _update_task(task_id, state="FAILURE", exception=str(e))
        logger.exception("Task %s failed", task_id)
    else:
        _update_task(task_id, state="SUCCESS", result=result)


class InMemoryTaskQueue:
    """Stand-in for the Celery app when no broker is configured."""

    def task(
        self,
        *args: Any,  # noqa: ARG002 mirrors Celery's task() signature
        **kwargs: Any,
    ) -> Callable[[Callable[..., Any]], TaskLike]:
        bind = kwargs.get("bind", False)
        name = kwargs.get("name")

        def _decorator(func: Callable[..., Any]) -> TaskLike:
            def apply_async(
                args: tuple[Any, ...] = (),
                kwargs: dict[str, Any] | None = None,
                **options: Any,  # noqa: ARG001 mirrors Celery's apply_async signature
            ) -> InMemoryAsyncResult:
                task_id = _register_pending()
                _worker_pool().submit(
                    _run_task, task_id, func, args, kwargs or {}, bind=bind
                )
                return InMemoryAsyncResult(task_id)

            # Celery attaches these to the decorated function; so do we, so the
            # call sites cannot tell which queue they are talking to.
            task = cast("Any", func)
            task.apply_async = apply_async
            task.name = name or func.__name__
            return cast("TaskLike", task)

        return _decorator


@lru_cache(maxsize=1)
def _backend() -> "Celery | InMemoryTaskQueue":
    """In-memory queue in local mode, Celery on Redis in server mode.

    Resolved on first use rather than at import, like _worker_pool: importing
    this module for a result handle or a type must not pick a backend from
    whatever settings said at import time.
    """
    if settings.is_local:
        return InMemoryTaskQueue()

    try:
        from celery import Celery  # noqa: PLC0415  optional dependency
    except ImportError as e:
        msg = "Server mode needs Celery. Install the 'server' extra."
        raise RuntimeError(msg) from e

    app = Celery(
        "pypsa_app",
        broker=settings.redis_url,
        backend=settings.redis_url,
        include=["pypsa_app.backend.tasks.jobs"],
    )
    app.conf.update(
        accept_content=["json"],
        result_expires=86400,
        worker_prefetch_multiplier=1,
        worker_max_tasks_per_child=10,
        task_soft_time_limit=3600,
        task_time_limit=7200,
        task_acks_late=True,
    )
    logger.info(
        "Initialized Celery with Redis backend",
        extra={"redis_url": settings.redis_url, "backend": "celery"},
    )
    return app


def __getattr__(name: str) -> "Celery | InMemoryTaskQueue":
    """Resolve `task_app` to the backend on first access.

    Keeps `from tasks.queue import task_app` in jobs.py and the worker's
    `celery -A ...tasks.queue.task_app` working without the import itself
    choosing a backend.
    """
    if name == "task_app":
        return _backend()
    raise AttributeError(name)


def get_result(task_id: str) -> AsyncResultLike:
    """A result handle for a task, from whichever queue this process uses.

    The choice lives in _backend and is read here. Callers used to re-derive it
    per poll by constructing a Celery AsyncResult and catching the AttributeError
    it happened to raise against a non-Celery app — which would stop working the
    moment that attribute access moved.
    """
    backend = _backend()
    if isinstance(backend, InMemoryTaskQueue):
        return InMemoryAsyncResult(task_id)
    from celery.result import AsyncResult  # noqa: PLC0415  optional dependency

    return cast("AsyncResultLike", AsyncResult(task_id, app=backend))
