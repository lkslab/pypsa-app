"""`LocalComputeBackend`: `ComputeBackend` over an in-process `ShellBackend`.

`ShellBackend` runs over runner's own runtime here (an unconfined
process, or a microVM when the worker's host has `/dev/kvm`). Its methods are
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
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.kernel.workdir import snakemake_cache_dir
from pypsa_app.backend.services.runs.compute import (
    JOB_LOG_DIRS,
    CollectResult,
    ComputeError,
    JobNotFoundError,
    contained_path,
    job_log_matches,
    require_valid_job_id,
    require_valid_workdir,
    valid_external_jobid,
)
from pypsa_app.backend.settings import settings
from runner.backend import JobNotFoundError as RunnerJobNotFoundError
from runner.backend import (
    LaunchError,
    LocalRunsDisabledError,
    RunnerBusyError,
    ShellBackend,
    WorkdirBusyError,
    build_backend,
)
from runner.config import RunnerConfig
from runner.settings import VmSettings
from runner.transport import TransportError
from runner.vmhost import VmHostError
from runner.vmimage import VmImageError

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

__all__ = ["LocalComputeBackend", "runner_config_from_settings"]

logger = logging.getLogger(__name__)


def runner_config_from_settings(settings: Settings) -> RunnerConfig:
    """Build runner's own config from the app's `RUN_*` and `VM_*` settings.

    Pure and side-effect free: builds a plain pydantic model, so it is
    unit-testable without the microvm extra installed (`build_backend` is the
    one that lazily imports the microVM transport). `cache_dir` is
    runner-wide, so every run, a registered directory's included, shares
    the app-wide between-workflow cache; it resolves from `vm.cache_dir`
    (`VM_CACHE_DIR`) when set, the app's own default otherwise.
    """
    vm = VmSettings()
    return RunnerConfig(
        local_runtime=settings.resolved_run_runtime,
        pixi_path=settings.pixi_path,
        # Snakemake refuses to run without a core count, and --keep-going lets
        # jobs with no dependency on a failed one run to completion, so a run
        # reports every reachable result and failure. Client args are appended
        # after these, so an explicit --cores N from a client still wins.
        default_snakemake_args=["--cores", "all", "--keep-going"],
        cache_dir=vm.cache_dir or str(snakemake_cache_dir()),
        max_vms=settings.run_vm_slots,
        vm=vm,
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
    unmapped `RuntimeError`. `RunnerBusyError` -> 503 is transient since
    every run VM slot is already held, so the flow's own retry policy
    applies. The `run-vm-slots` Prefect limit makes it near-unreachable in
    practice. `LocalRunsDisabledError` (`RUN_RUNTIME=disabled`) and
    `VmHostError` (the worker's host fails the microvm preflight, no
    `/dev/kvm` say) are config refusals, not something a retry fixes, so they
    map to 500 like `LaunchError`. `VmImageError` (the configured guest image
    will not load or boot) maps to 503 instead: when `VM_IMAGE` names a
    registry reference the per-run boot probe pulls it, and a network flake
    there is transient, so the flow's own retry policy applies the same as
    `RunnerBusyError`. `VmHostError` and `VmImageError` carry runner's
    own diagnostic message, which can name a filesystem path, so both are
    logged at WARNING with the original exception before raising a fixed,
    client-facing detail in its place.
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
    except RunnerBusyError as exc:
        raise ComputeError(503, str(exc)) from exc
    except TransportError as exc:
        raise ComputeError(503, str(exc)) from exc
    except ValueError as exc:
        raise ComputeError(500, str(exc)) from exc


class LocalComputeBackend:
    """`ComputeBackend` over a `ShellBackend` running in this process.

    Owns one private `asyncio` event loop for the lifetime of the instance,
    running every `ShellBackend` coroutine on it with `run_until_complete`.
    One instance is shared across every request in the API process (the
    registry hands out the same object) and one instance is built fresh per
    flow run in the worker process. `run_until_complete` raises if called
    again while the loop is already running one call, so a `threading.Lock`
    serializes every method onto the loop, one call at a time, rather than
    letting two overlapping callers crash.
    """

    def __init__(self, shell: ShellBackend) -> None:
        self._shell = shell
        self._loop = asyncio.new_event_loop()
        self._lock = threading.Lock()
        self._started = False

    @classmethod
    def from_settings(cls) -> LocalComputeBackend:
        """Build over runner's own runtime, configured from the app's settings.

        `build_backend` picks the transport `resolved_run_runtime` names
        (an unconfined process, or a microVM one when the host offers
        `/dev/kvm`), so the API process, which only ever constructs the
        adapter, never boot-probes an image, while the worker's own instance
        runs that probe lazily on its first `create` (see `create`).
        """
        return cls(build_backend(runner_config_from_settings(settings)))

    @property
    def study_config(self) -> dict[str, Any]:
        """Nothing: the model profile already describes this deployment."""
        return {}

    def create(
        self,
        job_id: str,
        spec: JobCreate,
        keep: list[str],  # noqa: ARG002 - the in-process shell has no mirror to protect
    ) -> JobStatusResponse:
        """Launch `job_id`, starting the shell first if this is its first call.

        A fresh `LocalComputeBackend` is built per flow run in the worker
        (see `from_settings`), so under the microvm runtime this lazy start
        pays a guest-image boot probe plus a host-wide VM sweep on
        every run, not once per worker. That costs a few seconds per run,
        by design rather than an oversight, and no caching across runs is
        planned.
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

    def find_job_logs(self, workdir: str, external_jobid: str) -> list[str]:
        require_valid_workdir(workdir)
        if not valid_external_jobid(external_jobid):
            return []
        root = posixpath.normpath(workdir)
        found: list[str] = []
        for rel in JOB_LOG_DIRS:
            base = Path(root) / rel
            if not base.is_dir():
                continue
            found.extend(
                posixpath.relpath(path.as_posix(), root)
                for path in sorted(base.rglob("*"))
                if path.is_file() and job_log_matches(path.name, external_jobid)
            )
        return found

    def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        require_valid_workdir(workdir)
        with self._lock, _map_errors():
            return self._loop.run_until_complete(self._shell.cancel(job_id, workdir))

    def delete(self, job_id: str, workdir: str) -> None:
        require_valid_workdir(workdir)
        with self._lock, _map_errors():
            self._loop.run_until_complete(self._shell.delete(job_id, workdir))

    def health(self) -> HealthResponse | None:
        """runner's own health payload, always reachable in-process."""
        with self._lock:
            return self._loop.run_until_complete(self._shell.health())

    def collect(
        self,
        job_id: str,  # noqa: ARG002 matches ComputeBackend interface
        workdir: str,  # noqa: ARG002 matches ComputeBackend interface
        pull: list[str] | None,  # noqa: ARG002 matches ComputeBackend interface
    ) -> CollectResult:
        """A local run already executes at the hub, nothing to pull."""
        return CollectResult()
