"""Tests for retention and the app-deletion sweep."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID, uuid4

from testbench.batches import BatchStore
from testbench.client import AppClient, TokenTotals
from testbench.config import BenchConfig
from testbench.evals.outcome import Outcome
from testbench.evals.report import BatchManifest
from testbench.otlp import SpanRecord
from testbench.store import SpanStore
from testbench.sweep import run_evals_once, run_once
from tests.fake_app import FakeApp

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator

import pytest

_DAY_NS = 86_400 * 10**9
_SERVICE = "pypsa-app-prod"


def _span(
    span_id: str,
    session_id: str | None,
    *,
    trace_id: str | None = None,
    name: str = "turn",
    end_ns: int | None = None,
    service: str | None = _SERVICE,
) -> SpanRecord:
    end = end_ns if end_ns is not None else time.time_ns()
    attributes = (
        {"pypsa_app.session_id": session_id, "pypsa_app.message_id": f"m-{span_id}"}
        if name == "turn" and session_id
        else {}
    )
    return SpanRecord(
        span_id=span_id,
        trace_id=trace_id or f"t-{span_id}",
        parent_span_id=None,
        name=name,
        kind=1,
        status_code=0,
        status_message=None,
        start_ns=end - 1,
        end_ns=end,
        attributes=attributes,
        resource={"service.name": service} if service else {},
        scope=None,
        session_id=None,
        message_id=None,
    )


@pytest.fixture
def store() -> SpanStore:
    return SpanStore(Path(":memory:"))


@pytest.fixture
async def client_and_fake() -> AsyncIterator[tuple[AppClient, FakeApp]]:
    fake = FakeApp()
    async with AppClient(BenchConfig(), transport=fake.transport) as client:
        yield client, fake


def test_delete_older_than_returns_session_ids_and_keeps_newer(
    store: SpanStore,
) -> None:
    now = time.time_ns()
    store.ingest(
        [
            _span("old", "s-old", end_ns=now - 10 * _DAY_NS),
            _span("new", "s-new", end_ns=now),
        ]
    )

    deleted = store.delete_older_than(now - 5 * _DAY_NS)

    assert deleted == ["s-old"]
    assert store.session_ids() == ["s-new"]


def test_delete_sessions_removes_unattributed_children_of_their_traces(
    store: SpanStore,
) -> None:
    store.ingest(
        [
            _span("child", None, trace_id="t1", name="chat gpt"),
            _span("turn1", "s1", trace_id="t1"),
            _span("other", "s2", trace_id="t2"),
        ]
    )

    store.delete_sessions(["s1"])

    assert store.span("child") is None
    assert store.span("turn1") is None
    assert store.span("other") is not None


def test_delete_sessions_with_no_ids_is_a_no_op(store: SpanStore) -> None:
    store.ingest([_span("a", "s1")])

    store.delete_sessions([])

    assert store.session_ids() == ["s1"]


async def test_retention_deletes_old_spans_when_days_set(
    store: SpanStore, client_and_fake: tuple[AppClient, FakeApp]
) -> None:
    client, _fake = client_and_fake
    now = time.time_ns()
    store.ingest(
        [_span("old", "s-old", end_ns=now - 10 * _DAY_NS), _span("new", "s-new")]
    )

    await run_once(store, client, BenchConfig(retention_days=5))

    assert store.session_ids() == ["s-new"]


async def test_retention_unset_keeps_everything(
    store: SpanStore, client_and_fake: tuple[AppClient, FakeApp]
) -> None:
    client, _fake = client_and_fake
    store.ingest([_span("old", "s-old", end_ns=time.time_ns() - 400 * _DAY_NS)])

    await run_once(store, client, BenchConfig())

    assert store.session_ids() == ["s-old"]


async def test_sweep_deletes_sessions_missing_from_the_admin_list(
    store: SpanStore, client_and_fake: tuple[AppClient, FakeApp]
) -> None:
    client, fake = client_and_fake
    kept = fake.add_foreign_session()
    store.ingest([_span("a", str(kept)), _span("b", "gone-session")])

    await run_once(store, client, BenchConfig(app_service_name=_SERVICE))

    assert store.session_ids() == [str(kept)]


async def test_sweep_leaves_other_services_untouched(
    store: SpanStore, client_and_fake: tuple[AppClient, FakeApp]
) -> None:
    client, _fake = client_and_fake
    store.ingest(
        [
            _span("a", "other-instance", service="another-app"),
            _span("b", "no-service", service=None),
        ]
    )

    await run_once(store, client, BenchConfig(app_service_name=_SERVICE))

    assert sorted(store.session_ids()) == ["no-service", "other-instance"]


async def test_sweep_without_service_name_deletes_nothing(
    store: SpanStore, client_and_fake: tuple[AppClient, FakeApp]
) -> None:
    client, _fake = client_and_fake
    store.ingest([_span("a", "gone-session")])

    await run_once(store, client, BenchConfig())

    assert store.session_ids() == ["gone-session"]


async def test_sweep_deletes_nothing_when_the_account_is_no_admin(
    store: SpanStore, client_and_fake: tuple[AppClient, FakeApp]
) -> None:
    client, fake = client_and_fake
    fake.admin = False
    store.ingest([_span("a", "gone-session")])

    await run_once(store, client, BenchConfig(app_service_name=_SERVICE))

    assert store.session_ids() == ["gone-session"]


async def test_sweep_deletes_nothing_when_the_admin_list_errors(
    store: SpanStore, client_and_fake: tuple[AppClient, FakeApp]
) -> None:
    client, fake = client_and_fake
    fake.admin_status_override = 500
    store.ingest([_span("a", "gone-session")])

    await run_once(store, client, BenchConfig(app_service_name=_SERVICE))

    assert store.session_ids() == ["gone-session"]


async def test_sweep_keeps_a_session_ingested_while_the_admin_list_loads(
    store: SpanStore, client_and_fake: tuple[AppClient, FakeApp]
) -> None:
    client, _fake = client_and_fake
    list_admin = client.admin_sessions

    async def list_then_ingest() -> list[dict[str, object]] | None:
        rows = await list_admin()
        store.ingest([_span("late", "late-session")])
        return rows

    client.admin_sessions = list_then_ingest  # type: ignore[method-assign]

    await run_once(store, client, BenchConfig(app_service_name=_SERVICE))

    assert store.session_ids() == ["late-session"]


_NOW = datetime(2026, 3, 1, tzinfo=UTC)


@pytest.fixture
def batches() -> Iterator[BatchStore]:
    opened = BatchStore(Path(":memory:"))
    yield opened
    opened.close()


def _interview(
    batches: BatchStore,
    fake: FakeApp,
    name: str,
    *,
    age_days: int,
    reused: bool = False,
) -> tuple[UUID, UUID]:
    project_id, session_id = uuid4(), uuid4()
    fake.projects.add(project_id)
    fake.project_records[project_id] = {"id": str(project_id), "name": name}
    fake.sessions.add(session_id)
    fake.session_records[session_id] = {"id": str(session_id)}
    outcome = Outcome.model_validate(
        {
            "name": name,
            "batch": "b1",
            "kind": "concept",
            "key": name,
            "assistant_model": "m",
            "session_id": session_id,
            "project_id": project_id,
            "status": "complete",
            "passed": True,
            "error": None,
            "turns_used": 1,
            "wall_seconds": 1.0,
            "tokens": TokenTotals(input=1, output=1),
            "sim_tokens": TokenTotals(input=1, output=1),
        }
    )
    batches.record("b1", outcome, name, 0, at=_NOW - timedelta(days=age_days))
    if reused:
        [row] = [r for r in batches.rows("b1") if r.interview == name]
        batches.record_reused("b2", f"{name}-reuse", row)
    return project_id, session_id


async def test_eval_sweep_deletes_expired_interviews_only(
    batches: BatchStore, client_and_fake: tuple[AppClient, FakeApp]
) -> None:
    client, fake = client_and_fake
    old_p, old_s = _interview(batches, fake, "old", age_days=10)
    new_p, new_s = _interview(batches, fake, "new", age_days=1)
    stranger = uuid4()
    fake.projects.add(stranger)
    fake.project_records[stranger] = {"id": str(stranger), "name": "old"}
    config = BenchConfig(retention_days=5)

    await run_evals_once(batches, client, config, now=_NOW)

    assert old_p not in fake.projects
    assert old_s not in fake.sessions
    assert {new_p, stranger} <= fake.projects
    assert new_s in fake.sessions
    assert [r.interview for r in batches.expired_interviews(_NOW)] == ["new"]
    [old_row] = [r for r in batches.rows("b1") if r.interview == "old"]
    assert old_row.status == "complete"


async def test_eval_sweep_keeps_a_supplied_project(
    batches: BatchStore, client_and_fake: tuple[AppClient, FakeApp]
) -> None:
    client, fake = client_and_fake
    project_id, session_id = _interview(batches, fake, "old", age_days=10)
    batches.start_batch(
        BatchManifest(batch="b1", started_at=_NOW, args={"project_id": str(project_id)})
    )

    await run_evals_once(batches, client, BenchConfig(retention_days=5), now=_NOW)

    assert session_id not in fake.sessions
    assert project_id in fake.projects
    assert batches.expired_interviews(_NOW) == []


async def test_eval_sweep_skips_reused_rows(
    batches: BatchStore, client_and_fake: tuple[AppClient, FakeApp]
) -> None:
    client, fake = client_and_fake
    _interview(batches, fake, "old", age_days=10, reused=True)

    await run_evals_once(batches, client, BenchConfig(retention_days=5), now=_NOW)

    deletes = [call for call in fake.calls if call[0] == "DELETE"]
    assert len(deletes) == 2
    assert batches.expired_interviews(_NOW) == []


async def test_eval_sweep_does_nothing_without_admin_or_retention(
    batches: BatchStore, client_and_fake: tuple[AppClient, FakeApp]
) -> None:
    client, fake = client_and_fake
    project_id, session_id = _interview(batches, fake, "old", age_days=10)

    fake.admin = False
    await run_evals_once(batches, client, BenchConfig(retention_days=5), now=_NOW)
    fake.admin = True
    await run_evals_once(batches, client, BenchConfig(), now=_NOW)

    assert project_id in fake.projects
    assert session_id in fake.sessions


async def test_eval_sweep_failure_keeps_the_row_for_next_time(
    batches: BatchStore, client_and_fake: tuple[AppClient, FakeApp]
) -> None:
    client, fake = client_and_fake
    project_id, session_id = _interview(batches, fake, "old", age_days=10)
    fake.delete_status = 500
    config = BenchConfig(retention_days=5)

    await run_evals_once(batches, client, config, now=_NOW)
    assert len(batches.expired_interviews(_NOW)) == 1

    fake.delete_status = None
    await run_evals_once(batches, client, config, now=_NOW)
    assert batches.expired_interviews(_NOW) == []
    assert project_id not in fake.projects
    assert session_id not in fake.sessions


def _auth_config() -> BenchConfig:
    return BenchConfig(
        app_service_name=_SERVICE,
        app_user="alice",
        app_email="alice@example.com",
        app_password="secret",
    )


async def test_sweep_recovers_from_an_expired_app_session(store: SpanStore) -> None:
    fake = FakeApp()
    fake.require_auth = True
    kept = fake.add_foreign_session()
    store.ingest([_span("a", str(kept)), _span("b", "gone-session")])
    config = _auth_config()
    async with AppClient(config, transport=fake.transport) as client:
        await client.login()
        fake.expire_session()
        await run_once(store, client, config)

    assert store.session_ids() == [str(kept)]


async def test_sweep_reads_a_persistent_401_as_a_failed_list_not_no_admin(
    store: SpanStore, caplog: pytest.LogCaptureFixture
) -> None:
    fake = FakeApp()
    fake.require_auth = True
    fake.admin_status_override = 401
    store.ingest([_span("a", "gone-session")])
    config = _auth_config()
    async with AppClient(config, transport=fake.transport) as client:
        await run_once(store, client, config)

    assert store.session_ids() == ["gone-session"]
    assert "admin session list failed" in caplog.text
    assert "no admin rights" not in caplog.text
