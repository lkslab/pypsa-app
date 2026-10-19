"""Instance registration, heartbeat and owner-gone checks."""

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, Uuid, literal, select, update

from pypsa_app.backend import liveness
from pypsa_app.backend.claims import db_now
from pypsa_app.backend.database import new_session
from pypsa_app.backend.models import Instance


def _row(instance_id: uuid.UUID) -> Instance | None:
    with new_session() as s:
        return s.get(Instance, instance_id)


def test_register_heartbeat_deregister(engine_db) -> None:
    instance_id = liveness.register()
    assert liveness.current_instance_id() == instance_id
    first = _row(instance_id)
    assert first is not None
    with new_session() as s:
        s.execute(
            update(Instance)
            .where(Instance.id == instance_id)
            .values(heartbeat_at=db_now(-timedelta(seconds=30)))
        )
        s.commit()
    stale = _row(instance_id).heartbeat_at
    liveness.heartbeat()
    assert _row(instance_id).heartbeat_at > stale
    liveness.deregister()
    assert _row(instance_id) is None


def test_heartbeat_reinserts_reaped_row(engine_db) -> None:
    instance_id = liveness.register()
    liveness.deregister()
    liveness.heartbeat()
    assert _row(instance_id) is not None


def test_live_instance_ids_excludes_stale(engine_db) -> None:
    instance_id = liveness.register()
    with new_session() as s:
        assert instance_id in set(s.scalars(liveness.live_instance_ids()))
        s.execute(
            update(Instance)
            .where(Instance.id == instance_id)
            .values(heartbeat_at=db_now(-liveness.STALE_AFTER - timedelta(seconds=5)))
        )
        s.commit()
        assert instance_id not in set(s.scalars(liveness.live_instance_ids()))


def test_owner_gone(engine_db) -> None:
    live = liveness.register()
    stale = uuid.uuid4()
    with new_session() as s:
        s.add(
            Instance(
                id=stale,
                started_at=utc_old(),
                heartbeat_at=utc_old(),
                hostname="h",
                pid=1,
            )
        )
        s.commit()
        gone = {
            None: True,
            uuid.uuid4(): True,
            stale: True,
            live: False,
        }
        for owner, expected in gone.items():
            result = s.scalar(select(liveness.owner_gone(_lit(owner))))
            assert bool(result) is expected, owner


def test_as_instance_overrides_current_id() -> None:
    other = uuid.uuid4()
    outside = liveness.current_instance_id()
    with liveness.as_instance(other):
        assert liveness.current_instance_id() == other
    assert liveness.current_instance_id() == outside


def utc_old() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None) - timedelta(hours=1)


def _lit(value: uuid.UUID | None) -> ColumnElement[uuid.UUID | None]:
    return literal(value, Uuid())


def test_live_worker_exists_sees_only_fresh_serving_instances(engine_db) -> None:
    assert not liveness.live_worker_exists(engine_db, "run")
    api = liveness.register()
    assert not liveness.live_worker_exists(engine_db, "run")
    worker = liveness.register(["run"])
    assert liveness.live_worker_exists(engine_db, "run")
    assert not liveness.live_worker_exists(engine_db, "task")
    liveness.heartbeat()  # keeps the kinds after a reap
    assert api != worker
    engine_db.execute(
        update(Instance)
        .where(Instance.id == worker)
        .values(heartbeat_at=db_now(-liveness.STALE_AFTER - timedelta(seconds=5)))
    )
    engine_db.commit()
    assert not liveness.live_worker_exists(engine_db, "run")


def test_reinserted_row_keeps_its_kinds(engine_db) -> None:
    instance_id = liveness.register(["run", "task"])
    liveness.deregister()
    liveness.heartbeat()
    row = _row(instance_id)
    assert row is not None
    assert row.kinds == ",run,task,"
