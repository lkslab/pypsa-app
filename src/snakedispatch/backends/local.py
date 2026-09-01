from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import signal
import sqlite3
import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

from snakedispatch.backends.base import (
    CHUNK_SIZE,
    CONTROL_DIR,
    SNKMT_DB_FILENAME,
    ComputeBackend,
    DirtyWorkdirError,
    KeyedPrepareResult,
    control_path,
)
from snakedispatch.config import (
    LocalConfig,  # noqa: TC001 re-exported and imported from this module at runtime
)
from snakedispatch.models import WorkflowFileInfo
from snakedispatch.utils import (
    build_wrapper_script,
    enforce_error_limit,
    rename_with_cleanup,
)

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator, Callable

logger = logging.getLogger(__name__)


# snakedispatch control files, safe to remove from an in-place work dir.
_CONTROL_FILES = (".run.sh", ".pid", ".exitcode", ".stdout.log", SNKMT_DB_FILENAME)


class LocalBackend(ComputeBackend):
    """Compute backend that runs workflows on the local machine."""

    accepts_workdir_key = True

    def __init__(self, config: LocalConfig) -> None:
        self._config = config

    def work_dir(self, job_id: str) -> str:
        return f"{self._config.scratch_dir}/jobs/{job_id}"

    def _scratch_dir(self) -> str:
        return self._config.scratch_dir

    async def _run_git_cmd(self, *args: str) -> str:
        """Run a git subprocess locally, returning stdout."""
        if "init" in args:
            Path(args[-1]).parent.mkdir(parents=True, exist_ok=True)
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            cmd_str = " ".join(args)
            msg = (
                f"git command failed (exit {proc.returncode}): {cmd_str}\n"
                f"stderr: {(stderr or b'').decode()}"
            )
            raise RuntimeError(msg)
        return (stdout or b"").decode()

    async def _copy_local_workflow(self, src: str, dst: str) -> None:
        await asyncio.to_thread(shutil.copytree, src, dst, dirs_exist_ok=True)

    async def prepare(
        self,
        job_id: str,
        workflow: str,
        git_ref: str | None = None,
    ) -> tuple[str, str | None, str | None]:
        Path(self._config.scratch_dir).mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240 quick local mkdir, heavy I/O already threaded
        return await super().prepare(job_id, workflow, git_ref)

    async def prepare_keyed(
        self,
        job_id: str,
        workdir_key: str | None,
        workflow_url: str,
        git_ref: str | None,
        *,
        workdir_path: str | None = None,
    ) -> KeyedPrepareResult:
        """Prepare the persistent keyed workdir, cloning or reusing it in place."""
        if workdir_path is not None:
            return await self._prepare_in_place(job_id, workdir_path, git_ref)
        if workdir_key is None:
            msg = "prepare_keyed needs either workdir_key or workdir_path"
            raise RuntimeError(msg)
        if self._config.workdir_root is None:
            msg = "workdir_root is not configured for this backend"
            raise RuntimeError(msg)
        clone_dir = Path(self._config.workdir_root) / workdir_key
        await asyncio.to_thread(clone_dir.parent.mkdir, parents=True, exist_ok=True)

        if not await asyncio.to_thread((clone_dir / ".git").exists):
            if await asyncio.to_thread(self._has_entries, clone_dir):
                msg = f"workdir '{workdir_key}' exists but is not a git repository"
                raise RuntimeError(msg)
            logger.info("Job %s: cloning %s into %s", job_id, workflow_url, clone_dir)
            await self._run_git_cmd("git", "clone", workflow_url, str(clone_dir))
        else:
            await asyncio.to_thread(self._remove_control_files, clone_dir)
            origin = (
                await self._run_git_cmd(
                    "git", "-C", str(clone_dir), "remote", "get-url", "origin"
                )
            ).strip()
            if origin != workflow_url:
                msg = (
                    f"workdir '{workdir_key}' is bound to origin {origin}, "
                    f"cannot run {workflow_url}"
                )
                raise RuntimeError(msg)

        await asyncio.to_thread(self._exclude_control_dir, clone_dir)

        if git_ref is not None:
            status = await self._run_git_cmd(
                "git", "-C", str(clone_dir), "status", "--porcelain"
            )
            if self._user_dirty(status):
                msg = f"workdir has local changes; cannot check out '{git_ref}'"
                raise DirtyWorkdirError(msg)
            await self._run_git_cmd(
                "git", "-C", str(clone_dir), "fetch", "origin", git_ref
            )
            await self._run_git_cmd(
                "git", "-C", str(clone_dir), "checkout", "--detach", "FETCH_HEAD"
            )

        sha = (
            await self._run_git_cmd("git", "-C", str(clone_dir), "rev-parse", "HEAD")
        ).strip()
        status = await self._run_git_cmd(
            "git", "-C", str(clone_dir), "status", "--porcelain"
        )
        dirty = self._user_dirty(status)

        await asyncio.to_thread(self._link_shared_dirs, clone_dir)

        return KeyedPrepareResult(
            work_dir=str(clone_dir), git_ref=git_ref, git_sha=sha, git_dirty=dirty
        )

    async def _prepare_in_place(
        self,
        job_id: str,
        workdir_path: str,
        git_ref: str | None,
    ) -> KeyedPrepareResult:
        """Run in a user-owned checkout, recording its HEAD without touching it.

        The working tree is the payload: no clone, no fetch, no checkout, no
        origin check. The only writes are the removal of stale control files
        and the git-exclude entry for the control dir.
        """
        work_dir = Path(workdir_path)
        if not await asyncio.to_thread((work_dir / ".git").is_dir):
            msg = f"workdir_path is not a git repository: {workdir_path}"
            raise RuntimeError(msg)
        if git_ref is not None:
            msg = (
                f"git_ref '{git_ref}' cannot be checked out in workdir_path "
                f"{workdir_path}; the working tree runs as-is"
            )
            raise RuntimeError(msg)

        logger.info("Job %s: running in place in %s", job_id, work_dir)
        await asyncio.to_thread(self._remove_control_files, work_dir)
        await asyncio.to_thread(self._exclude_control_dir, work_dir)

        sha = (
            await self._run_git_cmd("git", "-C", str(work_dir), "rev-parse", "HEAD")
        ).strip()
        status = await self._run_git_cmd(
            "git", "-C", str(work_dir), "status", "--porcelain"
        )

        return KeyedPrepareResult(
            work_dir=str(work_dir),
            git_ref=None,
            git_sha=sha,
            git_dirty=bool(status.strip()),
        )

    def _has_entries(self, path: Path) -> bool:
        """True when path is a directory holding at least one entry."""
        return path.is_dir() and any(path.iterdir())

    def _exclude_control_dir(self, clone_dir: Path) -> None:
        """Git-exclude the control dir so it never shows up as a local change."""
        entry = f"{CONTROL_DIR}/"
        exclude = clone_dir / ".git" / "info" / "exclude"
        existing = exclude.read_text() if exclude.exists() else ""
        if entry in existing.splitlines():
            return
        prefix = "" if not existing or existing.endswith("\n") else "\n"
        exclude.parent.mkdir(parents=True, exist_ok=True)
        with exclude.open("a") as f:
            f.write(f"{prefix}{entry}\n")

    def _link_shared_dirs(self, clone_dir: Path) -> None:
        """Symlink each configured shared dir into the clone, never clobbering."""
        for entry in self._config.shared_dirs:
            target = Path(entry).resolve()
            link = clone_dir / target.name
            if not link.exists() and not link.is_symlink():
                link.symlink_to(target)

    def _remove_control_files(self, wd: Path) -> None:
        """Delete per-job control files left by a previous run."""
        for name in _CONTROL_FILES:
            with contextlib.suppress(OSError):
                control_path(wd, name).unlink(missing_ok=True)

    def _user_dirty(self, status: str) -> bool:
        """True when porcelain output shows changes the backend did not create."""
        ignored = {Path(entry).name for entry in self._config.shared_dirs}
        return any(
            line[3:].strip().strip('"').rstrip("/") not in ignored
            for line in status.splitlines()
        )

    async def setup(
        self,
        job_id: str,  # noqa: ARG002 job_id part of the ComputeBackend interface
        work_dir: str,
        extra_files: dict[str, str] | None = None,
    ) -> None:
        if extra_files:
            for rel_path, content in extra_files.items():
                full_path = Path(work_dir) / rel_path
                full_path.parent.mkdir(parents=True, exist_ok=True)
                await asyncio.to_thread(full_path.write_text, content)
                logger.debug("Wrote setup file: %s", full_path)

    async def launch(
        self,
        job_id: str,
        work_dir: str,
        configfile: str | None,
        snakemake_args: list[str] | None = None,
        env_vars: dict[str, str] | None = None,
    ) -> None:
        self._validate_configfile(configfile)
        snkmt_db_path = str(control_path(Path(work_dir).resolve(), SNKMT_DB_FILENAME))  # noqa: ASYNC240 quick local path resolve, heavy I/O already threaded
        wrapper_content = build_wrapper_script(
            self._config.pixi_path,
            snkmt_db_path,
            CONTROL_DIR,
            configfile,
            snakemake_args,
            env_vars,
        )

        script_path = control_path(work_dir, ".run.sh")
        await asyncio.to_thread(script_path.parent.mkdir, parents=True, exist_ok=True)
        await asyncio.to_thread(script_path.write_text, wrapper_content)
        await asyncio.to_thread(script_path.chmod, 0o755)

        # Own session instead of nohup: macOS nohup dies with "can't detach
        # from console" under launchd services such as the CI runner.
        await asyncio.to_thread(
            subprocess.Popen,
            ["bash", f"{CONTROL_DIR}/{script_path.name}"],
            cwd=work_dir,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )

        pid_path = control_path(work_dir, ".pid")

        async def _pid_exists() -> bool:
            return await asyncio.to_thread(pid_path.exists)

        await self._poll_until_pid_file(job_id, work_dir, _pid_exists)

    async def monitor(
        self,
        job_id: str,
        work_dir: str,
        log_callback: Callable[[str], None],
        byte_offset: int = 0,
    ) -> int:
        log_path = control_path(work_dir, ".stdout.log")
        exitcode_path = control_path(work_dir, ".exitcode")
        offset = byte_offset
        consecutive_errors = 0

        def _read_from_offset(path: Path, off: int) -> bytes:
            with path.open("rb") as f:
                f.seek(off)
                return f.read()

        async def _drain_log(off: int) -> int:
            """Read new log data from offset, dispatch lines, return new offset."""
            if not log_path.exists():
                return off
            data = await asyncio.to_thread(_read_from_offset, log_path, off)
            if not data:
                return off
            text = data.decode("utf-8", errors="replace")
            for line in text.splitlines():
                log_callback(line)
            return off + len(data)

        while True:
            try:
                offset = await _drain_log(offset)

                if exitcode_path.exists():
                    code_str = (
                        await asyncio.to_thread(
                            exitcode_path.read_text, encoding="utf-8"
                        )
                    ).strip()
                    if code_str:
                        # Capture any log lines written between the last poll and exit
                        offset = await _drain_log(offset)
                        return int(code_str)
                    # File exists but is empty
                    # write race, so repoll on the next iteration
                    logger.debug("Job %s: .exitcode is empty, re-polling", job_id)

                consecutive_errors = 0

            except (OSError, ValueError) as exc:
                # Allow for hick ups
                consecutive_errors += 1
                enforce_error_limit(
                    consecutive_errors, f"Job {job_id}", exc, label="I/O errors"
                )

            await asyncio.sleep(self._config.poll_interval)

    async def check_job_status(self, job_id: str, work_dir: str) -> int | None:  # noqa: ARG002 job_id part of the ComputeBackend interface
        """Check if a job process has finished without blocking."""
        exitcode_path = control_path(work_dir, ".exitcode")
        if exitcode_path.exists():
            try:
                return int(exitcode_path.read_text(encoding="utf-8").strip())
            except (ValueError, OSError):
                return None
        pid_path = control_path(work_dir, ".pid")
        if pid_path.exists():
            try:
                pid = int(pid_path.read_text(encoding="utf-8").strip())
                os.kill(pid, 0)
            except (ProcessLookupError, PermissionError):
                return -1  # dead without exitcode
            except (ValueError, OSError):
                return None
            else:
                return None  # still running
        return None

    async def list_workflow_files(
        self,
        job_id: str,  # noqa: ARG002 job_id part of the ComputeBackend interface
        work_dir: str,
    ) -> list[WorkflowFileInfo]:
        wd = Path(work_dir)

        def _scan() -> list[WorkflowFileInfo]:
            files: list[WorkflowFileInfo] = []
            for p in wd.rglob("*"):
                if p.is_file() and not any(
                    part.startswith(".") for part in p.relative_to(wd).parts
                ):
                    st = p.stat()
                    if st.st_size > 0:
                        rel = str(p.relative_to(wd))
                        files.append(WorkflowFileInfo(path=rel, size=st.st_size))
            return files

        return await asyncio.to_thread(_scan)

    async def stream_file(
        self,
        job_id: str,  # noqa: ARG002 job_id part of the ComputeBackend interface
        work_dir: str,
        path: str,
    ) -> AsyncGenerator[bytes]:
        full_path = Path(work_dir) / path
        # FileNotFoundError propagates naturally from open()
        f = await asyncio.to_thread(full_path.open, "rb")
        try:
            while True:
                chunk = await asyncio.to_thread(f.read, CHUNK_SIZE)
                if not chunk:
                    break
                yield chunk
        finally:
            await asyncio.to_thread(f.close)

    async def sync_snkmt_db(self, job_id: str, work_dir: str, local_path: Path) -> None:  # noqa: ARG002 job_id part of the ComputeBackend interface
        """Sync the work dir's control-dir snkmt.db to local_path via sqlite3 backup."""
        src = control_path(Path(work_dir).resolve(), SNKMT_DB_FILENAME)  # noqa: ASYNC240 quick local path resolve, heavy I/O already threaded
        if not src.exists():
            return
        local_path.parent.mkdir(parents=True, exist_ok=True)

        def _backup() -> None:
            # Write to .tmp first, then atomically rename so readers
            # never see a partially-written file.
            tmp = local_path.with_suffix(".tmp")
            with (
                contextlib.closing(sqlite3.connect(str(src))) as source_conn,
                contextlib.closing(sqlite3.connect(str(tmp))) as dest_conn,
            ):
                source_conn.backup(dest_conn)
            rename_with_cleanup(tmp, local_path)

        await asyncio.to_thread(_backup)

    async def check_connectivity(self) -> bool:
        """Return True if the scratch dir or its parent exists."""
        try:
            scratch = Path(self._config.scratch_dir)
            return scratch.exists() or scratch.parent.exists()  # noqa: ASYNC240 quick local stat, heavy I/O already threaded
        except OSError:
            return False

    async def _kill_wrapper(self, job_id: str, wd: Path) -> None:
        """Terminate the wrapper process recorded in .pid, if any."""
        pid_path = control_path(wd, ".pid")
        if not pid_path.exists():
            return
        try:
            pid = int(pid_path.read_text().strip())
            os.kill(pid, signal.SIGTERM)
            await asyncio.sleep(5)
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError as exc:
            logger.debug("Process already gone for job %s: %s", job_id, exc)
        except (ValueError, OSError) as exc:
            logger.warning("Could not kill process for job %s: %s", job_id, exc)

    async def cleanup(
        self,
        job_id: str,
        work_dir: str,
    ) -> None:
        wd = Path(work_dir)
        await self._kill_wrapper(job_id, wd)
        if wd.exists():  # noqa: ASYNC240 quick local stat, heavy I/O already threaded
            await asyncio.to_thread(shutil.rmtree, wd, ignore_errors=True)
        logger.info("Cleaned up job %s at %s", job_id, work_dir)

    async def kill_in_place(self, job_id: str, work_dir: str) -> None:
        """Terminate the wrapper process of a keyed job, keeping all files."""
        await self._kill_wrapper(job_id, Path(work_dir))

    async def remove_control_files(self, job_id: str, work_dir: str) -> None:  # noqa: ARG002 job_id part of the ComputeBackend interface
        """Drop control files from a keyed work directory."""
        await asyncio.to_thread(self._remove_control_files, Path(work_dir))

    async def cleanup_in_place(self, job_id: str, work_dir: str) -> None:
        """Stop a keyed job and drop control files, keeping user content."""
        await self.kill_in_place(job_id, work_dir)
        await self.remove_control_files(job_id, work_dir)
        logger.info("Cleaned up keyed job %s at %s (dir kept)", job_id, work_dir)
