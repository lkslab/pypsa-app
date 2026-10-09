"""Behavioral tests for the in-process VM admission primitive."""

import asyncio
import contextlib

import pytest

from runner.percall.admission import VmAdmission
from runner.percall.executor import VmBusyError
from tests.helpers.waiting import async_wait_for


async def test_third_slot_waits_then_raises_when_total_cap_is_full() -> None:
    admission = VmAdmission(max_total=2, max_per_user=2, wait_seconds=0.05)

    async with admission.slot("a"), admission.slot("b"):
        with pytest.raises(VmBusyError):
            async with admission.slot("c"):
                pass


async def test_per_user_cap_blocks_same_user_but_not_another() -> None:
    admission = VmAdmission(max_total=10, max_per_user=1, wait_seconds=0.05)

    async with admission.slot("a"):
        with pytest.raises(VmBusyError):
            async with admission.slot("a"):
                pass

        async with admission.slot("b"):
            assert admission.active_for("b") == 1


async def test_timed_out_waiter_leaves_active_total_unchanged() -> None:
    admission = VmAdmission(max_total=1, max_per_user=1, wait_seconds=0.05)

    async with admission.slot("a"):
        assert admission.active_total == 1
        with pytest.raises(VmBusyError):
            async with admission.slot("b"):
                pass
        assert admission.active_total == 1
        assert admission.active_for("b") == 0

    assert admission.active_total == 0


async def test_exception_inside_block_still_releases_both_layers() -> None:
    admission = VmAdmission(max_total=1, max_per_user=1, wait_seconds=0.05)

    with contextlib.suppress(RuntimeError):
        async with admission.slot("a"):
            raise RuntimeError("boom")

    assert admission.active_total == 0
    assert admission.active_for("a") == 0

    async with admission.slot("a"):
        assert admission.active_total == 1


async def test_external_cancellation_while_waiting_on_global_releases_user_slot() -> (
    None
):
    # wait_seconds is long enough that only our explicit cancel() below can
    # end the wait -- a real timeout expiry is the already-covered path.
    admission = VmAdmission(max_total=1, max_per_user=1, wait_seconds=5)

    async with admission.slot("a"):

        async def waiter() -> None:
            async with admission.slot("b"):
                pass  # pragma: no cover - cancelled before ever admitted

        task = asyncio.create_task(waiter())
        await async_wait_for(
            lambda: admission.active_for("b") == 1 or None,
            timeout=2,
            interval=0.01,
            message="waiter never acquired the user slot",
        )

        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert admission.active_for("b") == 0
        assert admission.active_total == 1

    async with admission.slot("b"):
        assert admission.active_for("b") == 1
