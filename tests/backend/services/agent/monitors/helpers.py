"""Shared builders for the monitor tests."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


from pypsa_app.backend.models import (
    AgentMonitor,
    AgentSession,
    MonitorKind,
    MonitorState,
    Run,
)
from pypsa_app.backend.services.agent import monitors as monitors_module


def _monitor(
    *,
    kind: MonitorKind,
    state: MonitorState,
    outcome: dict[str, Any] | None,
    name: str = "widget",
    created_at: datetime | None = None,
    settled_at: datetime | None = None,
) -> AgentMonitor:
    return AgentMonitor(
        id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        subject_id=uuid.uuid4(),
        kind=kind,
        name=name,
        message="watching",
        state=state,
        outcome=outcome,
        created_at=created_at or datetime(2026, 1, 1, tzinfo=UTC),
        settled_at=settled_at,
    )


def _fired_run_monitor(db: Session, run: Run, session: AgentSession) -> AgentMonitor:
    monitor = monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.workflow,
        message="watching",
    )
    monitor.state = MonitorState.FIRED
    monitor.outcome = {"status": run.status.name, "exit_code": 1}
    db.commit()
    return monitor
