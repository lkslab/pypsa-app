"""The worker loop's riders: settle under task and delivery under turn."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pypsa_app.backend.models import (
        Job,
    )
    from pypsa_app.backend.settings import JobKind
    from pypsa_app.worker.loop import JobSignals
from tests.support.waiting import async_wait_for
from tests.worker.loop.helpers import (
    FakeRunner,
    FakeSpawner,
    _enqueue,
    _job,
    _mark_done,
    _passes,
    _running,
    _worker,
)

# -- riders, settle under task, delivery under turn ----------------------------


async def test_a_settle_job_waits_for_a_task_child_under_the_task_cap(
    engine_db,
) -> None:
    spawner = FakeSpawner()
    worker = _worker(spawner, kinds=frozenset({"task"}), caps={"task": 1})
    task_ref = _enqueue("clone")

    async with _running(worker):
        await async_wait_for(
            lambda: spawner.children or None,
            timeout=5.0,
            interval=0.02,
            message="the task is claimed",
        )
        settle_ref = _enqueue("settle")
        await _passes(worker)
        assert len(spawner.children) == 1
        assert _job(settle_ref, "settle").claimed_by is None

        _mark_done("clone", task_ref)
        spawner.children[0].finish()
        await async_wait_for(
            lambda: len(spawner.children) == 2 or None,
            timeout=5.0,
            interval=0.02,
            message="the settle is claimed",
        )
        assert spawner.children[1].kind == "settle"
        assert spawner.children[1].ref_id == settle_ref


async def test_a_settle_job_is_not_claimed_by_a_worker_without_task(
    engine_db,
) -> None:
    spawner = FakeSpawner()
    worker = _worker(spawner, kinds=frozenset({"run"}), caps={"run": 2, "task": 2})
    ref = _enqueue("settle")

    async with _running(worker):
        await _passes(worker)

    assert spawner.children == []
    assert _job(ref, "settle").claimed_by is None
    assert "settle" not in worker.kinds


async def test_a_settle_job_counts_against_the_task_cap(engine_db) -> None:
    spawner = FakeSpawner()
    worker = _worker(spawner, kinds=frozenset({"task"}), caps={"task": 1})
    _enqueue("settle")
    _enqueue("clone")

    async with _running(worker):
        await async_wait_for(
            lambda: spawner.children or None,
            timeout=5.0,
            interval=0.02,
            message="the settle is claimed",
        )
        await _passes(worker)
        assert len(spawner.children) == 1
        assert worker.held == {"task": 1}


async def test_delivery_is_served_only_with_a_runner(engine_db) -> None:
    async def runner(job: Job, signals: JobSignals) -> None:
        return None

    caps: dict[JobKind, int] = {"turn": 1}
    bare = _worker(FakeSpawner(), kinds=frozenset({"turn"}), caps=caps)
    assert "delivery" not in bare.kinds
    only_turn = _worker(
        FakeSpawner(), kinds=frozenset({"turn"}), caps=caps, runners={"turn": runner}
    )
    assert "delivery" not in only_turn.kinds
    both = _worker(
        FakeSpawner(),
        kinds=frozenset({"turn"}),
        caps=caps,
        runners={"turn": runner, "delivery": runner},
    )
    assert {"turn", "delivery"} <= both.kinds


async def test_a_delivery_waits_for_a_running_turn_under_the_turn_cap(
    engine_db,
) -> None:
    turn_runner = FakeRunner()
    delivery_runner = FakeRunner()
    delivery_runner.release.set()
    worker = _worker(
        FakeSpawner(),
        kinds=frozenset({"turn"}),
        caps={"turn": 1},
        runners={"turn": turn_runner, "delivery": delivery_runner},
    )
    _enqueue("turn")

    async with _running(worker):
        await async_wait_for(
            lambda: turn_runner.calls or None,
            timeout=5.0,
            interval=0.02,
            message="the turn is claimed",
        )
        delivery_ref = _enqueue("delivery")
        await _passes(worker, 6)
        assert delivery_runner.calls == []
        assert _job(delivery_ref, "delivery").claimed_by is None
        assert worker.held == {"turn": 1}

        turn_runner.release.set()
        await async_wait_for(
            lambda: delivery_runner.calls or None,
            timeout=5.0,
            interval=0.02,
            message="the delivery after the turn ends",
        )
        assert delivery_runner.calls[0][0].ref_id == delivery_ref


async def test_a_worker_without_a_delivery_runner_never_claims_one(
    engine_db,
) -> None:
    runner = FakeRunner()
    worker = _worker(
        FakeSpawner(),
        kinds=frozenset({"turn"}),
        caps={"turn": 2},
        runners={"turn": runner},
    )
    ref = _enqueue("delivery")

    async with _running(worker):
        await _passes(worker, 6)

    assert runner.calls == []
    assert _job(ref, "delivery").claimed_by is None
