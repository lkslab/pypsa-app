"""`ComputeBackend` over runner's `JobSurface`.

The only module under `pypsa_app` allowed to import runner's forbidden internals.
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

from pypsa_app.backend.errors import (
    ConflictError,
    NotFoundError,
    UnavailableError,
)
from pypsa_app.backend.services.runs.compute import (
    BackendBusyError,
    CollectResult,
    contained_path,
    require_valid_job_id,
    require_valid_workdir,
)
from pypsa_app.backend.settings import settings
from pypsa_app.backend.workdir.workdir import pixi_store_dir, snakemake_cache_dir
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
from runner.pixi import PixiLayout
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
    """Build runner's own config for local mode, which only runs `unsafe-process`."""
    return RunnerConfig(
        local_runtime="unsafe-process",
        pixi_path=settings.pixi_path,
        # Client args come after these, so an explicit --cores wins.
        default_snakemake_args=DEFAULT_SNAKEMAKE_ARGS,
        cache_dir=str(snakemake_cache_dir()),
        pixi=PixiLayout.from_root(str(pixi_store_dir())),
    )


@contextmanager
def _map_errors() -> Iterator[None]:
    """Translate runner's own exceptions to the error kinds.

    A `ValueError` here is a runner-side failure such as a corrupt control file,
    since `job_id` and `workdir` are validated before this is entered. Busy
    errors become `BackendBusyError` so `run_job.launch` can poll, and the rest
    of the unavailable cases are retried there as `UnavailableError`.
    `VmHostError` and `VmImageError` can name a filesystem path, so they are
    logged at WARNING and replaced by a fixed client-facing detail.
    """
    try:
        yield
    except RunnerJobNotFoundError as exc:
        raise NotFoundError(str(exc)) from exc
    except (LaunchError, LocalRunsDisabledError) as exc:
        raise UnavailableError(str(exc)) from exc
    except VmHostError as exc:
        logger.warning("Run VM host preflight failed", exc_info=True)
        msg = "the worker host cannot run microVMs"
        raise UnavailableError(msg) from exc
    except VmImageError as exc:
        logger.warning("Run VM guest image failed to load", exc_info=True)
        msg = "the run VM guest image failed to load"
        raise UnavailableError(msg) from exc
    except WorkdirBusyError as exc:
        raise ConflictError(str(exc)) from exc
    except (RunnerBusyError, VmBusyError) as exc:
        raise BackendBusyError(str(exc)) from exc
    except TransportError as exc:
        raise UnavailableError(str(exc)) from exc
    except (ValueError, ExecutorError) as exc:
        raise UnavailableError(str(exc)) from exc


class LocalComputeBackend:
    """`ComputeBackend` over a `JobSurface`, driven on one private event loop.

    The lock serializes calls because `run_until_complete` raises when re-entered.
    """

    def __init__(self, shell: JobSurface) -> None:
        self._shell = shell
        self._loop = asyncio.new_event_loop()
        self._lock = threading.Lock()
        self._started = False

    @classmethod
    def from_settings(cls) -> LocalComputeBackend:
        """Build over the exec host when `EXEC_HOST_URL` is set, else in process."""
        if settings.exec_host_url:
            secret = settings.exec_host_secret
            assert secret is not None  # noqa: S101 the settings validator pairs it with the URL
            return cls(ExecHostClient(settings.exec_host_url, secret))
        return cls(build_backend(runner_config_from_settings(settings)))

    def create(
        self,
        job_id: str,
        spec: JobCreate,
        keep: list[str],  # noqa: ARG002 - the in-process shell has no mirror to protect
    ) -> JobStatusResponse:
        """Launch `job_id`, starting the shell first if this is its first call, which
        probes the exec host's `/health`.
        """
        require_valid_job_id(job_id)
        with self._lock, _map_errors():
            if not self._started:
                self._loop.run_until_complete(self._shell.start())
                self._started = True
            # The client's job calls answer within 30 s, an install can take minutes.
            self._loop.run_until_complete(self._shell.ensure_env(spec.workdir_path))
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
