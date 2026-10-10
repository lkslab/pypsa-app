"""Which api instances are alive: registration, heartbeat and owner-gone checks.

Each api process registers a row in ``instances`` and bumps its heartbeat on its
own task, so a slow tick never ages it. Rows owned by an instance carry its id
without a foreign key, and ``owner_gone`` names the ones whose owner stopped.
"""

import asyncio
import contextlib
import contextvars
import logging
import os
import socket
import uuid
from collections.abc import Iterator
from datetime import timedelta

from sqlalchemy import ColumnElement, Select, delete, or_, select, update
from sqlalchemy.orm import QueryableAttribute

from pypsa_app.backend.claims import db_now
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Instance

logger = logging.getLogger(__name__)

HEARTBEAT_INTERVAL = 10.0
STALE_AFTER = timedelta(seconds=4 * HEARTBEAT_INTERVAL)

_process_instance_id = uuid.uuid4()
_override: contextvars.ContextVar[uuid.UUID | None] = contextvars.ContextVar(
    "instance_id_override", default=None
)


def current_instance_id() -> uuid.UUID:
    """This work's instance id: the context override, else the process's own."""
    return _override.get() or _process_instance_id


@contextlib.contextmanager
def as_instance(instance_id: uuid.UUID) -> Iterator[None]:
    """Act as another instance, to simulate a second api process in one test.

    asyncio tasks and ``to_thread`` copy the context, so the override follows the work.
    """
    token = _override.set(instance_id)
    try:
        yield
    finally:
        _override.reset(token)


def _insert_row(instance_id: uuid.UUID) -> None:
    with new_session() as db:
        now = db.execute(select(db_now())).scalar_one()
        db.add(
            Instance(
                id=instance_id,
                started_at=now,
                heartbeat_at=now,
                hostname=socket.gethostname()[:255],
                pid=os.getpid(),
            )
        )
        db.commit()


def register() -> uuid.UUID:
    """Take a fresh id for this boot and insert its row."""
    global _process_instance_id  # noqa: PLW0603 - the one process-wide id
    _process_instance_id = uuid.uuid4()
    _insert_row(_process_instance_id)
    return _process_instance_id


def heartbeat() -> None:
    """Bump this instance's heartbeat, re-inserting its row if it was reaped."""
    instance_id = current_instance_id()
    with new_session() as db:
        result = db.execute(
            update(Instance)
            .where(Instance.id == instance_id)
            .values(heartbeat_at=db_now())
        )
        db.commit()
        if result.rowcount:  # type: ignore[attr-defined]
            return
    logger.warning(
        "Instance row was gone, re-registering", extra={"instance_id": str(instance_id)}
    )
    _insert_row(instance_id)


def deregister() -> None:
    """Delete this instance's row."""
    with new_session() as db:
        db.execute(delete(Instance).where(Instance.id == current_instance_id()))
        db.commit()


async def run_heartbeat_loop() -> None:
    """Heartbeat every ``HEARTBEAT_INTERVAL`` seconds until cancelled."""
    while True:
        await asyncio.sleep(HEARTBEAT_INTERVAL)
        try:
            await asyncio.to_thread(heartbeat)
        except Exception:
            logger.warning(
                "Instance heartbeat failed",
                exc_info=True,
                extra={"instance_id": str(current_instance_id())},
            )


def live_instance_ids() -> Select[tuple[uuid.UUID]]:
    """Ids of instances whose heartbeat is within ``STALE_AFTER`` of the DB clock."""
    return select(Instance.id).where(Instance.heartbeat_at >= db_now(-STALE_AFTER))


def owner_gone(
    column: ColumnElement[uuid.UUID | None] | QueryableAttribute[uuid.UUID | None],
) -> ColumnElement[bool]:
    """True when ``column`` is NULL or names no live instance.

    NULL is spelled out: ``NOT IN`` is NULL (not true) for a NULL operand, so it
    would drop exactly the unowned rows.
    """
    return or_(column.is_(None), column.not_in(live_instance_ids()))
