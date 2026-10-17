"""`LocalComputeBackend`: `ComputeBackend` over runner's `JobSurface`.

The surface is an in-process `ShellBackend` in local mode (an unconfined
process) and an `ExecHostClient` in server mode. Its methods are
async, and the run flow is a synchronous Prefect flow polling in a loop, so
this hides that async surface behind one private event loop rather than an
`asyncio.run` per call, which would tear down and rebuild the loop (and,
for a real transport, whatever it holds open) on every single method call.

The only module under `pypsa_app` allowed to import runner's forbidden
internals (the `runner-toolkit` import-linter contract lists them).
Everywhere else reaches runner only through the `ComputeBackend` seam.
"""

from __future__ import annotations

import asyncio
import logging
import os
import posixpath
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from pypsa_app.backend.kernel.workdir import snakemake_cache_dir
from pypsa_app.backend.services.runs.compute import (
    CollectResult,
    ComputeBusyError,
    ComputeError,
    JobNotFoundError,
    contained_path,
    require_valid_job_id,
    require_valid_workdir,
)
from pypsa_app.backend.settings import settings
from runner.backend import JobNotFoundError as RunnerJobNotFoundError
from runner.backend import (
    LaunchError,
    LocalRunsDisabledError,
    RunnerBusyError,
    WorkdirBusyError,
    build_backend,
)
from runner.config import DEFAULT_SNAKEMAKE_ARGS, RunnerConfig
from runner.exechost.client import ExecHostClient
from runner.percall.executor import ExecutorError, VmBusyError
from runner.transport import TransportError
from runner.vmhost import VmHostError, VmImageError

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pypsa_app.backend.settings import Settings
    from runner.control import Stream
    from runner.models import (
        HealthResponse,
        JobCreate,
        JobStatusResponse,
        TailResponse,
    )
    from runner.protocols import JobSurface

__all__ = ["LocalComputeBackend", "runner_config_from_settings"]

logger = logging.getLogger(__name__)


def runner_config_from_settings(settings: Settings) -> RunnerConfig:
    """Build runner's own config for local mode, which only runs `unsafe-process`.

    Pure and side-effect free: builds a plain pydantic model. `cache_dir` is
    runner-wide, so every run, a registered directory's included, shares
    the app-wide between-workflow cache.
    """
    return RunnerConfig(
        local_runtime="unsafe-process",
        pixi_path=settings.pixi_path,
        # Client args are appended after these, so an explicit --cores N from
        # a client still wins.
        default_snakemake_args=DEFAULT_SNAKEMAKE_ARGS,
        cache_dir=str(snakemake_cache_dir()),
    )


@contextmanager
def _map_errors() -> Iterator[None]:
    """Translate runner's own exceptions to `ComputeError` subclasses.

    `job_id`/`workdir` are validated client-side before this is ever entered
    (`require_valid_job_id`, `require_valid_workdir`), so a `ValueError`
    reaching here was never one of those checks. It is a runner-side
    failure, a corrupt control file such as a partially written `exitcode`
    or `pid`, or a truncated `git.json`. `WorkdirBusyError` -> 409 reports a
    live sibling run's client-facing reason instead of escaping as an
    unmapped `RuntimeError`. `RunnerBusyError` and `VmBusyError` raise
    `ComputeBusyError` (503) since every VM slot of the exec host is held;
    the run flow's `launch` polls `create` on that alone. Any other
    `ExecutorError` (a workdir outside `EXEC_HOST_PROJECTS_ROOT`, say) is a
    500. `LocalRunsDisabledError` (`EXEC_RUNTIME=disabled`) and
    `VmHostError` (the exec host fails the microvm preflight, no
    `/dev/kvm` say) are config refusals, not something a retry fixes, so they
    map to 500 like `LaunchError`. `VmImageError` (the configured guest image
    will not load or boot) maps to 503 instead: when `VM_IMAGE` names a
    registry reference the per-run boot probe pulls it, and a network flake
    there is transient, so the task's retry policy applies, not the busy poll.
    `VmHostError` and `VmImageError` carry runner's own diagnostic message,
    which can name a filesystem path, so both are logged at WARNING with the
    original exception before raising a fixed, client-facing detail in its
    place.
    """
    try:
        yield
    except RunnerJobNotFoundError as exc:
        raise JobNotFoundError(404, str(exc)) from exc
    except (LaunchError, LocalRunsDisabledError) as exc:
        raise ComputeError(500, str(exc)) from exc
    except VmHostError as exc:
        logger.warning("Run VM host preflight failed", exc_info=True)
        raise ComputeError(500, "the worker host cannot run microVMs") from exc
    except VmImageError as exc:
        logger.warning("Run VM guest image failed to load", exc_info=True)
        raise ComputeError(503, "the run VM guest image failed to load") from exc
    except WorkdirBusyError as exc:
        raise ComputeError(409, str(exc)) from exc
    except (RunnerBusyError, VmBusyError) as exc:
        raise ComputeBusyError(str(exc)) from exc
    except TransportError as exc:
        raise ComputeError(503, str(exc)) from exc
    except (ValueError, ExecutorError) as exc:
        raise ComputeError(500, str(exc)) from exc


class LocalComputeBackend:
    """`ComputeBackend` over a `JobSurface`.

    Owns one private `asyncio` event loop for the lifetime of the instance,
    running every surface coroutine on it with `run_until_complete`.
    One instance is shared across every request in the API process (the
    registry hands out the same object) and one instance is built fresh per
    flow run in the worker process. `run_until_complete` raises if called
    again while the loop is already running one call, so a `threading.Lock`
    serializes every method onto the loop, one call at a time, rather than
    letting two overlapping callers crash.
    """

    def __init__(self, shell: JobSurface) -> None:
        self._shell = shell
        self._loop = asyncio.new_event_loop()
        self._lock = threading.Lock()
        self._started = False

    @classmethod
    def from_settings(cls) -> LocalComputeBackend:
        """Build over the exec host when `EXEC_HOST_URL` is set, else in process.

        In local mode no exec host runs and `build_backend` yields the
        unconfined in-process `ShellBackend`.
        """
        if settings.exec_host_url:
            secret = settings.exec_host_secret
            if secret is None:
                msg = "EXEC_HOST_SECRET is required when EXEC_HOST_URL is set"
                raise ComputeError(500, msg)
            return cls(ExecHostClient(settings.exec_host_url, secret))
        return cls(build_backend(runner_config_from_settings(settings)))

    def create(
        self,
        job_id: str,
        spec: JobCreate,
        keep: list[str],  # noqa: ARG002 - the in-process shell has no mirror to protect
    ) -> JobStatusResponse:
        """Launch `job_id`, starting the shell first if this is its first call.

        A fresh `LocalComputeBackend` is built per flow run in the worker
        (see `from_settings`); the start probes the exec host's `/health`.
        """
        require_valid_job_id(job_id)
        with self._lock, _map_errors():
            if not self._started:
                self._loop.run_until_complete(self._shell.start())
                self._started = True
            status, _created = self._loop.run_until_complete(
                self._shell.create(job_id, spec)
            )
        return status

    def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        require_valid_workdir(workdir)
        with self._lock, _map_errors():
            return self._loop.run_until_complete(self._shell.status(job_id, workdir))

    def tail(
        self,
        job_id: str,
        workdir: str,
        stream: Stream,
        offset: int,
        limit: int = 65536,
    ) -> TailResponse:
        require_valid_workdir(workdir)
        with self._lock, _map_errors():
            return self._loop.run_until_complete(
                self._shell.tail(job_id, workdir, stream, offset, limit)
            )

    def workdir_relative(self, workdir: str, path: str) -> str | None:
        require_valid_workdir(workdir)
        resolved = contained_path(workdir, path)
        if resolved is None:
            return None
        return posixpath.relpath(resolved, posixpath.normpath(workdir))

    def read_workdir_tail(self, workdir: str, path: str, limit: int) -> str | None:
        require_valid_workdir(workdir)
        resolved = contained_path(workdir, path)
        if resolved is None:
            return None
        try:
            with Path(resolved).open("rb") as handle:
                size = handle.seek(0, os.SEEK_END)
                handle.seek(max(0, size - limit))
                raw = handle.read(limit)
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
            return None
        return raw.decode("utf-8", errors="replace")

    def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        require_valid_workdir(workdir)
        with self._lock, _map_errors():
            return self._loop.run_until_complete(self._shell.cancel(job_id, workdir))

    def delete(self, job_id: str, workdir: str) -> None:
        require_valid_workdir(workdir)
        with self._lock, _map_errors():
            self._loop.run_until_complete(self._shell.delete(job_id, workdir))

    def health(self) -> HealthResponse | None:
        """The surface's health payload, `None` when the exec host is unreachable."""
        with self._lock:
            try:
                return self._loop.run_until_complete(self._shell.health())
            except (TransportError, ValueError):
                logger.warning("Exec host health probe failed", exc_info=True)
                return None

    def collect(
        self,
        job_id: str,  # noqa: ARG002 matches ComputeBackend interface
        workdir: str,  # noqa: ARG002 matches ComputeBackend interface
        pull: list[str] | None,  # noqa: ARG002 matches ComputeBackend interface
    ) -> CollectResult:
        """A local run already executes at the hub, nothing to pull."""
        return CollectResult()
