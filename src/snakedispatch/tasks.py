from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, cast

from snakedispatch import snkmt
from snakedispatch.models import TERMINAL_STATUSES, JobStatus, WorkflowFileInfo
from snakedispatch.utils import enforce_error_limit

if TYPE_CHECKING:
    from contextlib import AbstractAsyncContextManager
    from pathlib import Path

    from snakedispatch.backends.base import ComputeBackend
    from snakedispatch.store import JobRecord, JobStore


@dataclass
class ExecuteJobParams:
    """Per-job execution parameters (separate from store/backend)."""

    configfile: str | None = None
    git_ref: str | None = None
    workdir_key: str | None = None
    workdir_path: str | None = None
    snakemake_args: list[str] | None = None
    extra_files: dict[str, str] | None = None
    env_vars: dict[str, str] | None = None

    @property
    def workdir_lock_key(self) -> str | None:
        """Serialization key of the persistent workdir, None for ephemeral jobs."""
        return self.workdir_key or self.workdir_path


logger = logging.getLogger(__name__)

_LOOP_ERROR_THRESHOLD = 5


async def _sync_snkmt_counts(
    backend: ComputeBackend,
    job_id: str,
    work_dir: str,
    snkmt_db_path: Path,
    record: JobRecord,
) -> None:
    """Sync snkmt.db from backend and mutate record counts."""
    await backend.sync_snkmt_db(job_id, work_dir, snkmt_db_path)
    counts = snkmt.fetch_workflow_counts(snkmt_db_path)
    if counts:
        record.total_job_count, record.jobs_finished = counts


def _flush_logs(store: JobStore, job_id: str) -> None:
    """Flush buffered log lines to disk, swallowing I/O errors."""
    try:
        store.flush_logs_to_disk(job_id)
    except OSError:
        logger.warning("Log flush failed for %s", job_id, exc_info=True)


async def _try_sync_snkmt(
    backend: ComputeBackend,
    job_id: str,
    record: JobRecord,
    snkmt_db_path: Path,
) -> None:
    """Sync snkmt.db and update job counts, swallowing non-fatal errors."""
    if not record.work_dir:
        return
    try:
        await _sync_snkmt_counts(
            backend, job_id, record.work_dir, snkmt_db_path, record
        )
    except Exception:  # noqa: BLE001 non-fatal sync, swallow and log
        logger.warning("snkmt sync failed for %s", job_id, exc_info=True)


async def _flush_and_sync(
    store: JobStore,
    backend: ComputeBackend,
    job_id: str,
    record: JobRecord,
) -> None:
    """Flush buffered logs and sync snkmt counts for a running job."""
    _flush_logs(store, job_id)
    snkmt_db_path = store.get_snkmt_db_path(job_id)
    if snkmt_db_path:
        await _try_sync_snkmt(backend, job_id, record, snkmt_db_path)


async def _finalize_job(
    store: JobStore,
    backend: ComputeBackend,
    record: JobRecord,
    *,
    skip_snkmt_sync: bool = False,
) -> None:
    """Final sync of all job data at terminal state, then clear in-memory logs."""
    if not skip_snkmt_sync and record.work_dir:
        await _flush_and_sync(store, backend, record.job_id, record)
    else:
        _flush_logs(store, record.job_id)
    # Persist job metadata + clear in-memory state
    store.persist(record)
    store.clear_job_logs(record.job_id)


async def _try_cache_workflow_files(
    backend: ComputeBackend,
    job_id: str,
    work_dir: str,
) -> list[WorkflowFileInfo] | None:
    """List workflow files from the backend, swallowing errors."""
    try:
        return await backend.list_workflow_files(job_id, work_dir)
    except Exception:  # noqa: BLE001 caching is optional, swallow and log
        logger.warning("Failed to cache workflow files for %s", job_id, exc_info=True)
        return None


async def try_cleanup_job(
    backend: ComputeBackend,
    job_id: str,
    work_dir: str,
) -> None:
    """Run backend cleanup on an ephemeral job's workdir, swallowing errors."""
    try:
        await backend.cleanup(job_id, work_dir)
    except Exception:  # noqa: BLE001 cleanup is best-effort, swallow and log
        logger.warning("Background cleanup failed for job %s", job_id, exc_info=True)


async def try_cleanup_keyed_job(
    backend: ComputeBackend,
    job_id: str,
    work_dir: str,
    lock_key: str,
    workdir_locks: dict[str, asyncio.Lock],
    *,
    kill: bool,
) -> None:
    """Clean up an in-place job without disturbing a successor on the same workdir.

    lock_key is the job's workdir_key or workdir_path, whichever it ran under.
    Callers passing kill=True must schedule this before cancelling the job's
    execute task, so the pid file still belongs to the job being killed.
    Control files are only removed under that lock, never while another
    job runs in the shared workdir. Without a kill the job is long terminal,
    a busy key then means a successor already scrubbed its control files and
    the removal is skipped instead of blocking the caller.
    """
    try:
        if kill:
            await backend.kill_in_place(job_id, work_dir)
        lock = workdir_locks.setdefault(lock_key, asyncio.Lock())
        if not kill and lock.locked():
            logger.debug("Key busy, skipping control file removal for %s", job_id)
            return
        async with lock:
            await backend.remove_control_files(job_id, work_dir)
        logger.info("Cleaned up keyed job %s at %s (dir kept)", job_id, work_dir)
    except Exception:  # noqa: BLE001 cleanup is best-effort, swallow and log
        logger.warning("Keyed cleanup failed for job %s", job_id, exc_info=True)


async def _collect_results(
    backend: ComputeBackend,
    store: JobStore,
    job_id: str,
    work_dir: str,
    exit_code: int,
) -> None:
    """Cache the workflow file listing and mark the job finished."""
    workflow_files = await _try_cache_workflow_files(backend, job_id, work_dir)
    if workflow_files is not None:
        store.cache_workflow_files(job_id, workflow_files)
    store.mark_finished(job_id, exit_code)


async def execute_job(
    store: JobStore,
    backend: ComputeBackend,
    job_id: str,
    workflow: str | None,
    params: ExecuteJobParams | None = None,
    workdir_locks: dict[str, asyncio.Lock] | None = None,
) -> None:
    """Background task: prepare, launch, and monitor a Snakemake workflow.

    Jobs sharing a persistent workdir (same workdir_key or same workdir_path)
    are serialized FIFO via the workdir_locks registry. The job stays PENDING
    while it waits for that lock.
    """
    params = params or ExecuteJobParams()
    record = store.get_job(job_id)
    if record is None:
        msg = f"execute_job: job {job_id} not found in store"
        raise RuntimeError(msg)
    lock_key = params.workdir_lock_key
    lock: AbstractAsyncContextManager[object] = contextlib.nullcontext()
    if lock_key is not None and workdir_locks is not None:
        lock = workdir_locks.setdefault(lock_key, asyncio.Lock())
    try:
        async with lock:
            git_dirty: bool | None = None
            if lock_key is not None:
                keyed = await backend.prepare_keyed(
                    job_id,
                    params.workdir_key,
                    cast("str", workflow),
                    params.git_ref,
                    workdir_path=params.workdir_path,
                )
                work_dir = keyed.work_dir
                git_ref = keyed.git_ref
                git_sha = keyed.git_sha
                git_dirty = keyed.git_dirty
            else:
                work_dir, git_ref, git_sha = await backend.prepare(
                    job_id, cast("str", workflow), params.git_ref
                )
            store.mark_setup(job_id, work_dir, git_ref, git_sha, git_dirty=git_dirty)
            await backend.setup(job_id, work_dir, params.extra_files)

            store.mark_running(job_id)
            await backend.launch(
                job_id,
                work_dir,
                params.configfile,
                params.snakemake_args,
                params.env_vars,
            )

            def log_callback(line: str) -> None:
                store.push_log(job_id, line)

            exit_code = await backend.monitor(
                job_id, work_dir, log_callback, byte_offset=0
            )
            await _collect_results(backend, store, job_id, work_dir, exit_code)
            logger.info(
                "Job %s finished with status %s (exit %d)",
                job_id,
                record.status,
                exit_code,
            )

    except asyncio.CancelledError:
        if record.status not in TERMINAL_STATUSES:
            logger.info("Job %s was cancelled", job_id)
            store.mark_cancelled(job_id)
        raise

    except Exception as exc:
        logger.exception("Job %s failed with exception", job_id)
        store.mark_error(job_id, str(exc))
        raise

    finally:
        await _finalize_job(
            store,
            backend,
            record,
            skip_snkmt_sync=record.status in {JobStatus.CANCELLED, JobStatus.ERROR},
        )


async def sync_job_data_loop(
    store: JobStore,
    backend: ComputeBackend,
    sync_interval: float,
) -> None:
    """Periodically flush logs and sync snkmt counts for RUNNING jobs."""
    consecutive_errors = 0
    while True:
        await asyncio.sleep(sync_interval)
        try:
            jobs = store.all_jobs()
            consecutive_errors = 0
        except Exception as exc:  # noqa: BLE001 loop resilience, bounded by error limit
            consecutive_errors += 1
            enforce_error_limit(
                consecutive_errors,
                "sync_job_data_loop",
                exc,
                threshold=_LOOP_ERROR_THRESHOLD,
            )
            continue
        for job_id, record in jobs.items():
            if record.status != JobStatus.RUNNING:
                continue
            if not record.work_dir:
                continue

            try:
                exit_code = await backend.check_job_status(job_id, record.work_dir)
                if exit_code is not None:
                    logger.warning(
                        "Recovering stuck job %s (exit code %d)",
                        job_id,
                        exit_code,
                    )
                    store.mark_finished(job_id, exit_code)
                    store.persist(record)
                    if record.task and not record.task.done():
                        record.task.cancel()
                    continue
            except Exception:  # noqa: BLE001 one job's check failure must not stop the loop
                logger.warning(
                    "Failed to check job %s",
                    job_id,
                    exc_info=True,
                )

            await _flush_and_sync(store, backend, job_id, record)


async def gc_loop(
    store: JobStore,
    backend: ComputeBackend,
    max_age_hours: int,
    workdir_locks: dict[str, asyncio.Lock] | None = None,
) -> None:
    """Periodically remove terminal jobs older than max_age_hours."""
    consecutive_errors = 0
    while True:
        await asyncio.sleep(timedelta(hours=1).total_seconds())
        try:
            now = datetime.now(UTC)
            for job_id, record in list(store.all_jobs().items()):
                if record.status not in TERMINAL_STATUSES:
                    continue
                completed_at = record.completed_at or record.created_at
                age_hours = (now - completed_at) / timedelta(hours=1)
                if age_hours > max_age_hours:
                    logger.info(
                        "GC: cleaning stale job %s (age %.1fh since completion)",
                        job_id,
                        age_hours,
                    )
                    if record.work_dir:
                        lock_key = record.workdir_lock_key
                        if lock_key is not None:
                            # Persistent workdirs (keyed clones, user-owned
                            # checkouts) outlive their jobs, so only control
                            # files go. The aged-out job is long dead, never
                            # signal the shared pid.
                            await try_cleanup_keyed_job(
                                backend,
                                job_id,
                                record.work_dir,
                                lock_key,
                                workdir_locks if workdir_locks is not None else {},
                                kill=False,
                            )
                        else:
                            await try_cleanup_job(
                                backend,
                                job_id,
                                record.work_dir,
                            )
                    store.delete_job(job_id)
            consecutive_errors = 0
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 loop resilience, bounded by error limit
            consecutive_errors += 1
            enforce_error_limit(
                consecutive_errors, "GC loop", exc, threshold=_LOOP_ERROR_THRESHOLD
            )
