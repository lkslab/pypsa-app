"""The agent's detached cell-run jobs, against a fake push sink."""

import asyncio
import hashlib
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

import pypsa_app.backend.agent.cell_jobs as cell_jobs_module
from agent_contract.schemas import PushAck, PushBatch
from pypsa_app.backend.agent.main import create_app
from pypsa_app.backend.agent.push import PushSink
from runner.percall.executor import ExecutorError
from runner.percall.models import ExecConfig
from runner.percall.runtime import DisabledRuntime, ProcessRuntime
from tests.helpers.agent_asgi import StreamingASGITransport
from tests.helpers.agent_push import FakeSink, gone


def _body(
    tmp_path: Path,
    codes: list[str],
    *,
    report_id: str = "rep1",
    run_id: str = "r1",
    timeout: float = 30.0,
    ordered_at: float = 1.0,
) -> dict[str, Any]:
    exec_config = ExecConfig(
        python=sys.executable,
        timeout=30,
        output_cap=100_000,
        default_repo_url="https://example.com/wf.git",
        dryrun_timeout=30,
        report_run_timeout=30,
    )
    return {
        "run_id": run_id,
        "report_id": report_id,
        "push_url": f"http://api/api/v1/reports/{report_id}/runs/{run_id}/push",
        "token": "tok",
        "timeout": timeout,
        "ordered_at": ordered_at,
        "run": {
            "user_id": "u1",
            "cells": [
                {
                    "index": i,
                    "hash": hashlib.sha256(c.rstrip("\n").encode()).hexdigest(),
                    "code": c,
                }
                for i, c in enumerate(codes)
            ],
            "exec": exec_config.model_dump(mode="json"),
            "project": {"project_id": "p1", "workdir": str(tmp_path)},
        },
    }


async def _wait_for(predicate: Callable[[], bool], limit: float = 30) -> None:
    async with asyncio.timeout(limit):
        while not predicate():  # noqa: ASYNC110 polling a plain value
            await asyncio.sleep(0.01)


def _served(
    sinks: dict[str, PushSink] | PushSink, runtime: Any = None
) -> tuple[Any, httpx.AsyncClient]:
    def factory(url: str, token: str) -> PushSink:
        if isinstance(sinks, dict):
            return sinks[url.split("/")[-2]]
        return sinks

    app = create_app(runtime=runtime or ProcessRuntime(), sink_factory=factory)
    client = httpx.AsyncClient(
        transport=StreamingASGITransport(app), base_url="http://agent"
    )
    return app, client


def _names(sink: FakeSink) -> list[str]:
    return [name for _, name in sink.events]


async def test_post_cell_runs_pushes_the_events_and_a_final_complete(
    tmp_path: Path,
) -> None:
    sink = FakeSink()
    app, client = _served(sink)
    async with app.router.lifespan_context(app):
        response = await client.post(
            "/cell-runs", json=_body(tmp_path, ["print('hi')", "1 + 1"])
        )
        assert response.status_code == 202
        assert response.json() == {"accepted": True}
        await _wait_for(lambda: sink.final is not None)

    assert [s for s, _ in sink.events] == [1, 2, 3, 4, 5]
    assert _names(sink) == ["started", "cell", "started", "cell", "end"]
    assert sink.final == "complete"
    assert [b.final for b in sink.batches].count("complete") == 1


async def test_a_failing_cell_ends_in_a_final_error(tmp_path: Path) -> None:
    sink = FakeSink()
    app, client = _served(sink)
    async with app.router.lifespan_context(app):
        await client.post("/cell-runs", json=_body(tmp_path, ["1/0"]))
        await _wait_for(lambda: sink.final is not None)

    assert _names(sink)[-1] == "end"
    assert sink.final == "error"


async def test_closing_the_client_after_the_202_never_cancels_the_job(
    tmp_path: Path,
) -> None:
    sink = FakeSink()
    app, client = _served(sink)
    async with app.router.lifespan_context(app):
        response = await client.post(
            "/cell-runs", json=_body(tmp_path, ["import time; time.sleep(0.5)"])
        )
        assert response.status_code == 202
        await client.aclose()
        await _wait_for(lambda: sink.final is not None)

    assert sink.final == "complete"


async def test_a_second_post_for_the_same_report_replaces_the_first(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    closed: list[str] = []

    async def fake_run_cells(
        executor: object, *, cells: list[Any], **kwargs: Any
    ) -> AsyncIterator[dict[str, Any]]:
        tag = cells[0].code
        try:
            yield {"event": "started", "index": 0, "hash": "h"}
            if tag == "first":
                await asyncio.sleep(60)
            yield {"event": "end", "outcome": "done", "detail": None}
        finally:
            closed.append(tag)

    monkeypatch.setattr(cell_jobs_module, "run_cells", fake_run_cells)
    first, second = FakeSink(), FakeSink()
    app, client = _served({"r1": first, "r2": second})
    async with app.router.lifespan_context(app):
        await client.post("/cell-runs", json=_body(tmp_path, ["first"], run_id="r1"))
        await _wait_for(lambda: bool(first.events))
        await client.post("/cell-runs", json=_body(tmp_path, ["second"], run_id="r2"))
        await _wait_for(lambda: second.final is not None)

    assert sorted(closed) == ["first", "second"]
    assert second.final == "complete"
    assert first.final is None


async def test_a_replace_with_an_older_order_is_refused_and_the_live_job_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def fake_run_cells(
        executor: object, *, cells: list[Any], **kwargs: Any
    ) -> AsyncIterator[dict[str, Any]]:
        yield {"event": "started", "index": 0, "hash": "h"}
        await asyncio.sleep(0.5)
        yield {"event": "end", "outcome": "done", "detail": None}

    monkeypatch.setattr(cell_jobs_module, "run_cells", fake_run_cells)
    live, stale = FakeSink(), FakeSink()
    app, client = _served({"r2": live, "r1": stale})
    async with app.router.lifespan_context(app):
        await client.post(
            "/cell-runs", json=_body(tmp_path, ["b"], run_id="r2", ordered_at=2.0)
        )
        await _wait_for(lambda: bool(live.events))
        late = await client.post(
            "/cell-runs", json=_body(tmp_path, ["a"], run_id="r1", ordered_at=1.0)
        )
        assert late.json() == {"accepted": False}
        await _wait_for(lambda: live.final is not None)

    assert live.final == "complete"
    assert stale.events == []
    assert stale.final is None


async def test_a_replaced_job_pushes_nothing_while_its_child_tears_down(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def fake_run_cells(
        executor: object, *, cells: list[Any], **kwargs: Any
    ) -> AsyncIterator[dict[str, Any]]:
        yield {"event": "started", "index": 0, "hash": "h"}
        try:
            await asyncio.sleep(60)
        finally:
            raise ExecutorError(500, "teardown failed")
        yield {}  # pragma: no cover

    monkeypatch.setattr(cell_jobs_module, "run_cells", fake_run_cells)
    first, second = FakeSink(), FakeSink()
    app, client = _served({"r1": first, "r2": second})
    async with app.router.lifespan_context(app):
        await client.post(
            "/cell-runs", json=_body(tmp_path, ["x"], run_id="r1", ordered_at=1.0)
        )
        await _wait_for(lambda: bool(first.events))
        seen = len(first.events)
        await client.post(
            "/cell-runs", json=_body(tmp_path, ["x"], run_id="r2", ordered_at=2.0)
        )
        await _wait_for(lambda: bool(second.events))
        await asyncio.sleep(0.1)

    assert first.final is None
    assert [e for e in first.events[seen:] if e[1] == "end"] == []


async def test_runs_of_different_reports_run_side_by_side(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    hold = asyncio.Event()

    async def fake_run_cells(
        executor: object, **kwargs: Any
    ) -> AsyncIterator[dict[str, Any]]:
        yield {"event": "started", "index": 0, "hash": "h"}
        await hold.wait()
        yield {"event": "end", "outcome": "done", "detail": None}

    monkeypatch.setattr(cell_jobs_module, "run_cells", fake_run_cells)
    a, b = FakeSink(), FakeSink()
    app, client = _served({"r1": a, "r2": b})
    async with app.router.lifespan_context(app):
        await client.post("/cell-runs", json=_body(tmp_path, ["x"], report_id="A"))
        await client.post(
            "/cell-runs", json=_body(tmp_path, ["x"], report_id="B", run_id="r2")
        )
        await _wait_for(lambda: bool(a.events) and bool(b.events))
        hold.set()
        await _wait_for(lambda: a.final is not None and b.final is not None)

    assert (a.final, b.final) == ("complete", "complete")


async def test_a_cancel_ack_stops_a_sleeping_cell(tmp_path: Path) -> None:
    def behavior(batch: PushBatch, attempt: int) -> PushAck | None:
        if any(e.event == "started" for e in batch.events):
            return PushAck(acked_seq=batch.events[-1].seq, cancel=True)
        return None

    sink = FakeSink(behavior)
    app, client = _served(sink)
    async with app.router.lifespan_context(app):
        await client.post(
            "/cell-runs", json=_body(tmp_path, ["import time; time.sleep(60)"])
        )
        await _wait_for(lambda: sink.final is not None, limit=10)

    assert sink.final == "cancelled"
    assert "end" not in _names(sink)


async def test_a_short_timeout_pushes_end_timeout_and_a_final_error(
    tmp_path: Path,
) -> None:
    sink = FakeSink()
    app, client = _served(sink)
    async with app.router.lifespan_context(app):
        await client.post(
            "/cell-runs",
            json=_body(tmp_path, ["import time; time.sleep(60)"], timeout=0.5),
        )
        await _wait_for(lambda: sink.final is not None, limit=10)

    ends = [e for b in sink.batches for e in b.events if e.event == "end"]
    assert [(e.data["outcome"], e.data["detail"]) for e in ends] == [
        ("timeout", "The run exceeded its time limit")
    ]
    assert sink.final == "error"


async def test_push_gone_stops_the_job_without_retries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def endless(executor: object, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield {"event": "started", "index": 0, "hash": "h"}
        await asyncio.sleep(60)

    monkeypatch.setattr(cell_jobs_module, "run_cells", endless)
    sink = FakeSink(gone)
    app, client = _served(sink)
    async with app.router.lifespan_context(app):
        await client.post("/cell-runs", json=_body(tmp_path, ["1"]))
        await _wait_for(lambda: bool(sink.batches))
        jobs = app.state.jobs
        await _wait_for(lambda: not jobs._jobs)

    assert len(sink.batches) == 1
    assert sink.final is None


async def test_an_executor_error_pushes_end_error_with_its_detail(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def busy(executor: object, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        msg = "VM busy"
        raise ExecutorError(msg)
        yield  # pragma: no cover

    monkeypatch.setattr(cell_jobs_module, "run_cells", busy)
    sink = FakeSink()
    app, client = _served(sink)
    async with app.router.lifespan_context(app):
        await client.post("/cell-runs", json=_body(tmp_path, ["1"]))
        await _wait_for(lambda: sink.final is not None)

    end = next(e for b in sink.batches for e in b.events if e.event == "end")
    assert end.data == {"outcome": "error", "detail": "VM busy"}
    assert sink.final == "error"


async def test_a_stream_ending_without_an_end_finishes_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def short(executor: object, **kwargs: Any) -> AsyncIterator[dict[str, Any]]:
        yield {"event": "started", "index": 0, "hash": "h"}

    monkeypatch.setattr(cell_jobs_module, "run_cells", short)
    sink = FakeSink()
    app, client = _served(sink)
    async with app.router.lifespan_context(app):
        await client.post("/cell-runs", json=_body(tmp_path, ["1"]))
        await _wait_for(lambda: sink.final is not None)

    assert _names(sink) == ["started"]
    assert sink.final == "error"


async def test_draining_answers_503(tmp_path: Path) -> None:
    app, client = _served(FakeSink())
    async with app.router.lifespan_context(app):
        app.state.jobs.draining = True
        response = await client.post("/cell-runs", json=_body(tmp_path, ["1"]))

    assert response.status_code == 503


async def test_an_exec_disabled_runtime_answers_503(tmp_path: Path) -> None:
    app, client = _served(FakeSink(), runtime=DisabledRuntime())
    async with app.router.lifespan_context(app):
        response = await client.post("/cell-runs", json=_body(tmp_path, ["1"]))

    assert response.status_code == 503
    assert response.json() == {"detail": "Code execution is disabled on this instance"}
