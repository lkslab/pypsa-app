"""Tests for the merged session list: GET /api/sessions over ASGITransport."""

from __future__ import annotations

from datetime import UTC
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import httpx

from testbench.batches import batch_index
from testbench.client import TokenTotals
from testbench.evals.outcome import CheckRecord, Outcome, RunRecord, write_outcome
from testbench.otlp import decode_traces
from testbench.sessions import list_sessions, parse_app_datetime
from testbench.store import SpanStore
from tests.helpers.otlp import turn_payload

if TYPE_CHECKING:
    from fastapi import FastAPI

    from tests.fake_app import FakeApp


def _outcome(**overrides: Any) -> Outcome:
    defaults: dict[str, Any] = {
        "name": "batch-topic-fr",
        "batch": "batch",
        "kind": "study",
        "key": "topic",
        "topic": "topic",
        "country": "FR",
        "assistant_model": None,
        "session_id": uuid4(),
        "project_id": uuid4(),
        "status": "complete",
        "error": None,
        "turns_used": 3,
        "bundle_produced": True,
        "runs": [
            RunRecord(
                run_id=uuid4(), status="complete", verdict="pass", wall_seconds=1.5
            )
        ],
        "figures": [],
        "checks": {
            "scoping": CheckRecord(passed=True, specs=[]),
            "pre-bundle": None,
            "post-oracle": None,
        },
        "closure": "satisfied",
        "post_result_turns": 1,
        "wall_seconds": 12.3,
        "tokens": TokenTotals(input=100, output=50),
        "sim_tokens": TokenTotals(input=10, output=5),
    }
    defaults.update(overrides)
    return Outcome.model_validate(defaults)


def _write_membership(
    results_dir: Path,
    *,
    batch: str,
    interview: str,
    session_id: Any,
    status: str = "complete",
) -> None:
    interview_dir = results_dir / batch / interview
    interview_dir.mkdir(parents=True, exist_ok=True)
    write_outcome(
        interview_dir,
        _outcome(batch=batch, name=interview, session_id=session_id, status=status),
    )


async def _post(http_client: httpx.AsyncClient, payload: bytes) -> None:
    response = await http_client.post(
        "/v1/traces",
        content=payload,
        headers={"content-type": "application/x-protobuf"},
    )
    assert response.status_code == httpx.codes.OK


def _expected_tokens(*payloads: bytes) -> tuple[int, int]:
    input_tokens = 0
    output_tokens = 0
    for payload in payloads:
        for record in decode_traces(payload):
            input_tokens += int(record.attributes.get("gen_ai.usage.input_tokens") or 0)
            output_tokens += int(
                record.attributes.get("gen_ai.usage.output_tokens") or 0
            )
    return input_tokens, output_tokens


def _row(rows: list[dict[str, Any]], session_id: str) -> dict[str, Any]:
    return next(row for row in rows if row["id"] == session_id)


async def test_known_session_two_turns_summed_tokens_and_app_fields(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    """A session known to both sources: the app's timestamps here are naive
    UTC (FakeApp's wire format matches the real app's, no offset), so this
    also pins the regression where max()-ing a naive updated_at against the
    tz-aware last_span_at used to raise TypeError and 500 the route.
    """
    app, http_client, fake = testbench_app
    client = app.state.client
    project_id = uuid4()
    session_id = UUID((await client.create_session(project_id, "eval-session"))["id"])
    updated_at = fake.session_records[session_id]["updated_at"]
    assert updated_at == "2024-01-01T00:00:00.000000"

    payload_1 = await turn_payload(str(session_id), "m1")
    payload_2 = await turn_payload(str(session_id), "m2")
    await _post(http_client, payload_1)
    await _post(http_client, payload_2)

    response = await http_client.get("/api/sessions")

    assert response.status_code == httpx.codes.OK
    row = _row(response.json(), str(session_id))
    assert row["known_to_app"] is True
    assert row["name"] == "eval-session"
    assert row["model"] == app.state.config.assistant_model
    assert row["turns"] == 2
    expected_input, expected_output = _expected_tokens(payload_1, payload_2)
    assert row["input_tokens"] == expected_input
    assert row["output_tokens"] == expected_output
    # The span times (now) are far later than the naive 2024 app timestamp,
    # so last_activity must have picked the span side - proving the naive
    # value was normalized to a comparable, correctly-ordered UTC datetime.
    assert row["last_activity"] == row["last_span_at"]


async def test_app_session_without_spans_has_zero_turns(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    client = app.state.client
    session_id = UUID((await client.create_session(uuid4(), "empty-session"))["id"])

    response = await http_client.get("/api/sessions")

    row = _row(response.json(), str(session_id))
    assert row["known_to_app"] is True
    assert row["turns"] == 0
    assert row["input_tokens"] == 0
    assert row["output_tokens"] == 0
    assert row["last_span_at"] is None
    assert row["last_activity"] == row["updated_at"]


async def test_span_only_session_is_known_to_app_false(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, _fake = testbench_app
    await _post(http_client, await turn_payload("span-only-session", "m1"))

    response = await http_client.get("/api/sessions")

    row = _row(response.json(), "span-only-session")
    assert row["known_to_app"] is False
    assert row["name"] is None
    assert row["turns"] == 1


async def test_membership_fields_filled_from_outcome_json(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    config = app.state.config
    member_session = str(uuid4())
    await _post(http_client, await turn_payload(member_session, "m1"))
    _write_membership(
        config.results_dir,
        batch="batch-a",
        interview="batch-a-topic-fr",
        session_id=member_session,
        status="complete",
    )

    response = await http_client.get("/api/sessions")

    row = _row(response.json(), member_session)
    assert row["batch"] == "batch-a"
    assert row["interview"] == "batch-a-topic-fr"
    assert row["status"] == "complete"


async def test_batch_filter_is_exact_and_excludes_unlabeled_rows(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    config = app.state.config
    in_batch = str(uuid4())
    no_batch = str(uuid4())
    await _post(http_client, await turn_payload(in_batch, "m1"))
    await _post(http_client, await turn_payload(no_batch, "m1"))
    _write_membership(
        config.results_dir,
        batch="batch-a",
        interview="batch-a-topic-fr",
        session_id=in_batch,
    )

    response = await http_client.get("/api/sessions", params={"batch": "batch-a"})

    ids = {row["id"] for row in response.json()}
    assert ids == {in_batch}


async def test_status_filter_is_exact_and_excludes_unlabeled_rows(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    config = app.state.config
    stalled_session = str(uuid4())
    no_status_session = str(uuid4())
    await _post(http_client, await turn_payload(stalled_session, "m1"))
    await _post(http_client, await turn_payload(no_status_session, "m1"))
    _write_membership(
        config.results_dir,
        batch="batch-a",
        interview="batch-a-topic-fr",
        session_id=stalled_session,
        status="stalled",
    )

    response = await http_client.get("/api/sessions", params={"status": "stalled"})

    ids = {row["id"] for row in response.json()}
    assert ids == {stalled_session}


def test_nonexistent_results_directory_yields_no_membership(tmp_path: Path) -> None:
    index = batch_index(tmp_path / "does-not-exist")
    assert index == {}


def test_unparsable_outcome_file_is_skipped(tmp_path: Path) -> None:
    interview_dir = tmp_path / "batch" / "interview"
    interview_dir.mkdir(parents=True)
    (interview_dir / "outcome.json").write_text("not json")

    index = batch_index(tmp_path)

    assert index == {}


async def test_unreachable_app_degrades_to_span_derived_rows(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    _app, http_client, fake = testbench_app
    await _post(http_client, await turn_payload("still-visible", "m1"))
    fake.unreachable = True

    response = await http_client.get("/api/sessions")

    assert response.status_code == httpx.codes.OK
    row = _row(response.json(), "still-visible")
    assert row["known_to_app"] is False
    assert row["name"] is None


async def test_sessions_sorted_by_last_activity_descending_none_last(
    testbench_app: tuple[FastAPI, httpx.AsyncClient, FakeApp],
) -> None:
    app, http_client, _fake = testbench_app
    client = app.state.client
    no_spans_id = UUID((await client.create_session(uuid4(), "no-spans"))["id"])
    await _post(http_client, await turn_payload("older", "m1"))
    await _post(http_client, await turn_payload("newer", "m1"))

    response = await http_client.get("/api/sessions")

    ids = [row["id"] for row in response.json()]
    assert ids.index("newer") < ids.index("older")
    assert str(no_spans_id) in ids


async def test_none_last_activity_sorts_after_every_dated_row(tmp_path: Path) -> None:
    """`list_sessions` directly, against a stub client, for the `None`-last
    sort rule an app session with no timestamps at all can trigger - real
    FakeApp sessions always carry a fixed `updated_at`, so this drives the
    seam below the ASGI app instead."""
    store = SpanStore(Path(":memory:"))
    try:
        store.ingest(decode_traces(await turn_payload("dated", "m1")))

        class _StubClient:
            async def list_sessions(self) -> list[dict[str, Any]]:
                return [
                    {
                        "id": "undated",
                        "name": "undated",
                        "model": None,
                        "project_id": None,
                        "created_at": None,
                        "updated_at": None,
                    }
                ]

        rows = await list_sessions(store, _StubClient(), tmp_path)
    finally:
        store.close()

    ids = [row.id for row in rows]
    assert ids == ["dated", "undated"]


def test_parse_app_datetime_treats_offsetless_string_as_utc() -> None:
    parsed = parse_app_datetime("2026-09-10T23:57:07.083078")

    assert parsed is not None
    assert parsed.tzinfo == UTC


def test_parse_app_datetime_keeps_an_explicit_offset() -> None:
    parsed = parse_app_datetime("2026-09-10T23:57:07.083078+02:00")

    assert parsed is not None
    assert parsed.utcoffset() is not None
    assert parsed.utcoffset().total_seconds() == 7200


def test_parse_app_datetime_of_none_is_none() -> None:
    assert parse_app_datetime(None) is None
