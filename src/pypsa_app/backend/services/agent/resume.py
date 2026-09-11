"""Autonomously resume an agent session when its run reaches a terminal state.

A run created by an agent turn links back to its chat (`Run.agent_session_id`).
Once such a run truly settles (after output import), the reconcile loop injects a
compact result payload as a fresh user turn so the agent continues on its own.
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select, update

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.engine import CursorResult
    from sqlalchemy.orm import Session

    from pypsa_app.backend.services.agent.turns import TurnRegistry
    from pypsa_app.backend.services.backend_registry import BackendRegistry

from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import (
    AgentMessage,
    Run,
    RunStatus,
    utcnow,
)
from pypsa_app.backend.services.agent.bundle import settle_bundle_run
from pypsa_app.backend.services.agent.history import build_history
from pypsa_app.backend.services.backend_registry import is_local_backend
from pypsa_app.backend.services.project_workdir import project_dir
from pypsa_app.backend.services.run_live import prefect_log_text

logger = logging.getLogger(__name__)


def heal_orphaned_streaming() -> int:
    """Settle every streaming message to interrupted, run once at startup.

    A hard process death skips a turn's persist step, stranding its row at status
    "streaming" with its in-memory buffer gone. find_pending_resumes then skips
    that session for good. At startup no turn is live yet, so every streaming row
    is provably orphaned and safe to settle. Returns the count healed.

    Sound only for a single API process: with more than one worker a sibling may
    be genuinely streaming, so liveness must move off the in-memory buffer first.
    """
    with new_session() as db:
        result = db.execute(
            update(AgentMessage)
            .where(AgentMessage.status == "streaming")
            .values(status="interrupted")
        )
        db.commit()
        return cast("CursorResult[Any]", result).rowcount


_LOG_TAIL_LINES = 100
_LOG_TAIL_MAX_BYTES = 4000
# Bounded window kept while streaming, generous enough for a clean line split.
_LOG_READ_WINDOW = _LOG_TAIL_MAX_BYTES * 8
_LOGS_UNAVAILABLE = "logs unavailable"
_FAILURE_STATUSES = {RunStatus.FAILED, RunStatus.CRASHED}
# Cancelled runs are user-stopped, so resuming them would re-engage stopped work.
_RESUME_STATUSES = {RunStatus.COMPLETED, RunStatus.FAILED, RunStatus.CRASHED}


def find_pending_resumes() -> list[uuid.UUID]:
    """Claim resumable linked runs that have not resumed yet, at most once.

    A claimed run is marked resumed and committed before its turn starts, so a
    crash in that window drops the resume for good. Claimed runs are never
    retried. Returns the claimed run ids.

    Skips a run whose session is mid-turn so a second turn never streams into it
    concurrently. Such a run stays unclaimed and is retried once the session
    settles. A message stranded "streaming" by a crash would defer its resume
    forever, so heal_orphaned_streaming settles those at startup.
    """
    with new_session() as db:
        runs = db.scalars(
            select(Run).where(
                Run.agent_session_id.isnot(None),
                Run.status.in_(_RESUME_STATUSES),
                Run.agent_resumed.is_(False),
            )
        ).all()
        run_ids: list[uuid.UUID] = []
        for run in runs:
            session = run.agent_session
            if session is None or any(
                m.status == "streaming" for m in session.messages
            ):
                continue
            run.agent_resumed = True
            run_ids.append(run.id)
        db.commit()
    return run_ids


def _truncate_tail(text: str) -> str:
    """The last lines of ``text``, bounded to a byte budget past that."""
    tail = "\n".join(text.splitlines()[-_LOG_TAIL_LINES:])
    if len(tail) > _LOG_TAIL_MAX_BYTES:
        tail = tail[-_LOG_TAIL_MAX_BYTES:]
    return tail


def _log_tail(run: Run, registry: BackendRegistry) -> str:
    """The last log lines of a failed run, degrading to a note on any failure.

    A local run has no Snakedispatch client to read from; its log lives in
    Prefect under the run's own id (the flow run it executes as). This runs
    on a plain thread (``_prepare_resume`` under ``asyncio.to_thread``), so
    bridging into the async Prefect client with ``asyncio.run`` is safe here.

    An HPC run's console is read with bounded ``tail`` calls rather than
    ``iter_console_lines``. Resume fires for CRASHED and FAILED rows, and
    both can be *forced* terminals the reconcile poller wrote while the
    remote launcher job itself is still alive (a lost heartbeat,
    ``RUN_MAX_DURATION``). ``iter_console_lines`` follows a still-running job
    forever in that case, hanging this resume turn. This wants only the log
    so far, so it stops at the first empty chunk instead of live-following.
    """
    # A local run has no launcher job to read from, its log lives in Prefect.
    # Same for an HPC run whose job was never actually submitted (`git_sha`
    # unset): the wrapper flow's own Prefect log carries that failure's
    # context instead.
    if is_local_backend(run.backend) or run.git_sha is None:
        try:
            text = asyncio.run(prefect_log_text(run.id))
        except Exception:
            logger.warning("Log fetch failed for run %s", run.id, exc_info=True)
            return _LOGS_UNAVAILABLE
        return _truncate_tail(text) or _LOGS_UNAVAILABLE

    backend = registry.get_backend(run.backend_id)
    if backend is None or run.project is None:
        return _LOGS_UNAVAILABLE
    try:
        window: deque[str] = deque()
        size = 0
        # The launcher is keyed by the run's own id.
        job_id = str(run.id)
        workdir = str(project_dir(run.project))
        offset = 0
        while True:
            chunk = backend.tail(job_id, workdir, "console", offset)
            data = chunk.data
            if not data:
                break
            offset = chunk.next_offset
            for line in data.splitlines():
                window.append(line)
                size += len(line) + 1
                while window and size - (len(window[0]) + 1) >= _LOG_READ_WINDOW:
                    size -= len(window.popleft()) + 1
        text = "\n".join(window)
    except Exception:
        logger.warning("Log fetch failed for run %s", run.id, exc_info=True)
        return _LOGS_UNAVAILABLE
    return _truncate_tail(text) or _LOGS_UNAVAILABLE


def _build_message_text(db: Session, run: Run, registry: BackendRegistry) -> str:
    """The injected user turn with status, imported networks, an optional
    bundle verdict, and a failure log tail."""
    networks = run.networks
    listed = ", ".join(f"{n.name} ({n.id})" for n in networks) if networks else "none"
    status_line = f"Run {run.id} finished with status {run.status.value}"
    if run.exit_code is not None:
        status_line += f" (exit code {run.exit_code})"
    lines = [
        f"{status_line}.",
        f"Imported networks: {listed}",
    ]
    if run.kind == "bundle":
        lines += ["", settle_bundle_run(db, run)]
    if run.status in _FAILURE_STATUSES:
        lines += ["", "Recent logs:", _log_tail(run, registry)]
    return "\n".join(lines)


def _prepare_resume(
    run_id: uuid.UUID, registry: BackendRegistry
) -> dict[str, Any] | None:
    """Build the payload and message rows for a resume, run in a thread.

    Returns the kwargs for TurnRegistry.start, or None when there is nothing to resume
    (run gone, unlinked, or the session was deleted without nulling the link).
    """
    with new_session() as db:
        run = db.get(Run, run_id)
        if run is None or run.agent_session_id is None:
            return None
        # A deleted session does not null the link under SQLite (FK off), so the
        # run still matches find_pending_resumes. Skip it rather than crash.
        session = run.agent_session
        if session is None:
            return None

        text = _build_message_text(db, run, registry)
        run_name = run.configfile or run.workflow
        # An "event" turn, a system-styled chat row the model still reads as user.
        user_message = AgentMessage(
            session_id=session.id,
            role="event",
            parts={
                "version": 1,
                "parts": [
                    {"type": "text", "text": text},
                    {
                        "type": "run-ref",
                        "run_id": str(run.id),
                        "name": run_name,
                    },
                ],
            },
        )
        assistant_message = AgentMessage(
            session_id=session.id, role="assistant", parts={}, status="streaming"
        )
        db.add_all([user_message, assistant_message])
        session.updated_at = utcnow()
        db.commit()
        db.refresh(session)

        history = build_history(session)
        project = session.project
        return {
            "session_id": session.id,
            "message_id": assistant_message.id,
            "user_id": run.user_id or session.user_id,
            "history": history,
            "prompt": text,
            "project_id": session.project_id,
            "workflow_url": project.workflow_url if project else None,
            "workdir": project_dir(project) if project else None,
            "model": session.model,
            "instructions": session.instructions,
        }


async def start_resume_turn(
    run_id: uuid.UUID, registry: BackendRegistry, turns: TurnRegistry
) -> None:
    """Resume the run's session on the loop, contained so it cannot kill reconcile."""
    try:
        kwargs = await asyncio.to_thread(_prepare_resume, run_id, registry)
    except Exception:
        logger.warning("Resume preparation failed for run %s", run_id, exc_info=True)
        return
    if kwargs is None:
        return
    try:
        turns.start(**kwargs)
    except Exception:
        logger.warning("Resume turn start failed for run %s", run_id, exc_info=True)
