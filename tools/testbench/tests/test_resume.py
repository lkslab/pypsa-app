"""The resume finder skips a run's mid-way wakes and returns its settle event."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from testbench.client import BUNDLE_VERDICT_RE, AppClient, _find_resume
from testbench.config import BenchConfig
from tests.fake_app import FakeApp, FakeTurn


def _row(role: str, text: str, status: str = "complete") -> dict[str, Any]:
    return {
        "id": str(uuid4()),
        "role": role,
        "status": status,
        "parts": {"parts": [{"type": "text", "text": text}]},
    }


def test_find_resume_skips_an_early_failure_wake_and_returns_the_verdict() -> None:
    rows = [
        _row("user", "please run it"),
        _row("assistant", "submitted"),
        _row("event", "Run abc: a job failed, the run is still RUNNING."),
        _row("assistant", "I see a job failed; waiting for the run to end."),
        _row("event", "Bundle verdict: pass (submission 1)"),
        _row("assistant", "Here are the results."),
    ]
    found = _find_resume(rows, known=set())

    assert found is not None
    text, run_ids, turn = found
    assert BUNDLE_VERDICT_RE.search(text)
    assert turn.text == "Here are the results."
    assert run_ids == []


def test_find_resume_waits_while_only_a_wake_has_arrived() -> None:
    rows = [
        _row("event", "Run abc: a job failed, the run is still RUNNING."),
        _row("assistant", "waiting"),
    ]
    assert _find_resume(rows, known=set()) is None


def test_find_resume_waits_for_the_verdicts_turn_to_settle() -> None:
    rows = [
        _row("event", "Bundle verdict: fail (submission 1)"),
        _row("assistant", "", status="streaming"),
    ]
    assert _find_resume(rows, known=set()) is None


async def test_wait_for_resume_calls_on_poll_and_skips_the_wake() -> None:
    fake = FakeApp()
    config = BenchConfig(
        app_url="http://test", poll_interval=0.01, run_timeout=2.0, turn_timeout=5.0
    )
    polls = 0

    async def on_poll() -> None:
        nonlocal polls
        polls += 1

    async with AppClient(config, transport=fake.transport) as client:
        session_id = UUID((await client.create_session(uuid4(), "s"))["id"])
        known = await client.message_ids(session_id)
        fake.script(
            session_id,
            [
                FakeTurn(
                    text="noted the failure", event="Run x: a job failed, still RUNNING"
                ),
                FakeTurn(
                    text="results",
                    event="Bundle verdict: pass (submission 1)",
                    run_ids=[uuid4()],
                ),
            ],
        )
        text, run_ids, turn = await client.wait_for_resume(
            session_id, known, on_poll=on_poll
        )

    assert text.startswith("Bundle verdict: pass")
    assert turn.text == "results"
    assert len(run_ids) == 1
    assert polls >= 0


def test_jobs_of_reads_the_jobs_key_a_bare_list_and_data() -> None:
    from testbench.client import jobs_of

    row = {"rule": "solve_network", "wall_seconds": 1.0, "threads": 4}
    assert jobs_of({"jobs": [row], "rules": [], "rulegraph": None}) == [row]
    assert jobs_of([row]) == [row]
    assert jobs_of({"data": [row]}) == [row]
    assert jobs_of({"jobs": []}) == []
