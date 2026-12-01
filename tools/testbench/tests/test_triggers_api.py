"""Trigger, batch and settings routes over ASGITransport with a fake Starter."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
import pytest

from testbench.api import create_app
from testbench.batches import BatchStore
from testbench.config import BenchConfig
from testbench.triggers import TriggerStore
from tests.helpers.batch_fakes import FakeStarter, VersionClient, settle

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

BODY: dict[str, Any] = {"name": "mine", "schedule": "0 4 * * *", "tier": "regression"}


class Harness:
    def __init__(self, http: httpx.AsyncClient, starter: FakeStarter) -> None:
        self.http = http
        self.starter = starter


@pytest.fixture
async def h(tmp_path: Path) -> AsyncIterator[Harness]:
    config = BenchConfig(results_dir=tmp_path)
    batches = BatchStore(Path(":memory:"))
    triggers = TriggerStore(Path(":memory:"))
    starter = FakeStarter()
    client = VersionClient({"version": "1.0+gabc", "agent_models": ["m"]})
    app = create_app(
        config,
        batches=batches,
        triggers=triggers,
        client=client,  # type: ignore[arg-type]
        starter=starter,
    )
    worker = asyncio.create_task(app.state.runner.work_forever())
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as http:
        yield Harness(http, starter)
    worker.cancel()
    await asyncio.gather(worker, return_exceptions=True)
    batches.close()
    triggers.close()


async def test_first_get_seeds_two_disabled_triggers(h: Harness) -> None:
    rows = (await h.http.get("/api/triggers")).json()
    assert [r["name"] for r in rows] == ["regression nightly", "capability weekly"]
    assert not any(r["enabled"] for r in rows)


async def test_crud_round_trip(h: Harness) -> None:
    created = await h.http.post("/api/triggers", json=BODY)
    assert created.status_code == 201
    tid = created.json()["id"]
    updated = await h.http.put(
        f"/api/triggers/{tid}", json={**BODY, "name": "renamed", "enabled": True}
    )
    assert updated.json()["name"] == "renamed"
    assert updated.json()["enabled"] is True
    listed = (await h.http.get("/api/triggers")).json()
    assert "renamed" in [r["name"] for r in listed]
    assert (await h.http.delete(f"/api/triggers/{tid}")).status_code == 204
    assert (await h.http.delete(f"/api/triggers/{tid}")).status_code == 404
    assert (await h.http.put(f"/api/triggers/{tid}", json=BODY)).status_code == 404


@pytest.mark.parametrize(
    "patch",
    [
        {"schedule": "not a cron"},
        {"schedule": "0 0 30 2 *"},
        {"kind": "pr"},
        {"schedule": None},
    ],
)
async def test_bad_trigger_is_422(h: Harness, patch: dict[str, Any]) -> None:
    assert (
        await h.http.post("/api/triggers", json={**BODY, **patch})
    ).status_code == 422
    made = (await h.http.post("/api/triggers", json=BODY)).json()["id"]
    put = await h.http.put(f"/api/triggers/{made}", json={**BODY, **patch})
    assert put.status_code == 422


async def test_run_now_goes_through_running_to_finished(h: Harness) -> None:
    tid = (await h.http.post("/api/triggers", json=BODY)).json()["id"]
    run = await h.http.post(f"/api/triggers/{tid}/run")
    assert run.status_code == 202
    batch = run.json()["batch"]
    await settle(lambda: h.starter.processes)
    assert "--tier" in h.starter.processes[0].argv
    rows = (await h.http.get("/api/batches", params={"trigger_id": tid})).json()
    assert [r["state"] for r in rows] == ["running"]
    h.starter.processes[0].exit(3, "no stamp")
    await settle(lambda: h.starter.processes[0].tail == "no stamp")
    for _ in range(200):
        rows = (await h.http.get("/api/batches")).json()
        if rows[0]["state"] == "failed":
            break
        await asyncio.sleep(0)
    assert rows[0]["batch"] == batch
    assert (rows[0]["state"], rows[0]["stderr_tail"]) == ("failed", "no stamp")
    listed = (await h.http.get("/api/triggers")).json()
    assert [t["last_state"] for t in listed if t["id"] == tid] == ["failed"]


async def test_two_runs_go_one_after_the_other(h: Harness) -> None:
    tid = (await h.http.post("/api/triggers", json=BODY)).json()["id"]
    await h.http.post(f"/api/triggers/{tid}/run")
    await h.http.post(f"/api/triggers/{tid}/run")
    await settle(lambda: h.starter.processes)
    await asyncio.sleep(0)
    assert len(h.starter.processes) == 1
    h.starter.processes[0].exit(0)
    await settle(lambda: len(h.starter.processes) == 2)


async def test_cancel_queued_and_running(h: Harness) -> None:
    tid = (await h.http.post("/api/triggers", json=BODY)).json()["id"]
    first = (await h.http.post(f"/api/triggers/{tid}/run")).json()["batch"]
    second = (await h.http.post(f"/api/triggers/{tid}/run")).json()["batch"]
    await settle(lambda: h.starter.processes)
    queued = await h.http.post(f"/api/batches/{second}/cancel")
    assert queued.json()["state"] == "cancelled"
    assert (await h.http.post(f"/api/batches/{second}/cancel")).status_code == 409
    assert (await h.http.post(f"/api/batches/{first}/cancel")).status_code == 200
    assert h.starter.processes[0].terminated
    assert (await h.http.post("/api/batches/nope/cancel")).status_code == 404


async def test_run_unknown_trigger_is_404(h: Harness) -> None:
    assert (await h.http.post("/api/triggers/99/run")).status_code == 404


async def test_settings_round_trip(h: Harness) -> None:
    body = {
        "k": 3,
        "threshold": 0.8,
        "prices": {
            "m": {"input": 1.0, "output": 2.0, "cache_read": 0.1, "cache_write": 1.5}
        },
    }
    put = await h.http.put("/api/settings", json=body)
    assert put.status_code == 200
    assert (await h.http.get("/api/settings")).json() == put.json()
    assert put.json()["k"] == 3
