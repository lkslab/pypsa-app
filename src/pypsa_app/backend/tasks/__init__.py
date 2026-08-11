"""Task queue backend, job definitions, and dispatch helpers."""

from typing import TYPE_CHECKING

from pypsa_app.backend.tasks.dispatch import (
    get_task_status_response,
    queue_task,
)
from pypsa_app.backend.tasks.jobs import (
    get_explore_task,
    get_plot_task,
    get_statistics_batch_task,
    get_statistics_task,
    import_network_from_file_task,
    import_network_from_url_task,
    import_run_outputs_task,
)
from pypsa_app.backend.tasks.queue import (
    AsyncResultLike,
    InMemoryAsyncResult,
    InMemoryTaskQueue,
    TaskLike,
    get_result,
)

if TYPE_CHECKING:
    from celery import Celery

__all__ = [
    "AsyncResultLike",
    "InMemoryAsyncResult",
    "InMemoryTaskQueue",
    "TaskLike",
    "get_explore_task",
    "get_plot_task",
    "get_result",
    "get_statistics_batch_task",
    "get_statistics_task",
    "get_task_status_response",
    "import_network_from_file_task",
    "import_network_from_url_task",
    "import_run_outputs_task",
    "queue_task",
    "task_app",
]


def __getattr__(name: str) -> "Celery | InMemoryTaskQueue":
    """Resolve `task_app` lazily through the queue module's own `__getattr__`."""
    if name == "task_app":
        from pypsa_app.backend.tasks import queue  # noqa: PLC0415  keeps it lazy

        return queue.task_app
    raise AttributeError(name)
