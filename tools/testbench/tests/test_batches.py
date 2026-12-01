"""The batch store: recording, the reuse window, membership and rows."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest

from testbench.batches import BatchStore
from testbench.client import TokenTotals
from testbench.evals.outcome import ExpectationResult, Outcome
from testbench.evals.pricing import CostParts
from testbench.evals.report import BatchManifest

if TYPE_CHECKING:
    from collections.abc import Iterator

T0 = datetime(2026, 1, 10, 12, 0, tzinfo=UTC)


@pytest.fixture
def store() -> Iterator[BatchStore]:
    opened = BatchStore(Path(":memory:"))
    yield opened
    opened.close()


def _outcome(**overrides: Any) -> Outcome:
    defaults: dict[str, Any] = {
        "name": "b1-case",
        "batch": "b1",
        "kind": "concept",
        "key": "case",
        "assistant_model": "m",
        "session_id": uuid4(),
        "project_id": uuid4(),
        "status": "complete",
        "passed": True,
        "expectations": [
            ExpectationResult(
                name="stage", expected="results", observed="results", result="pass"
            )
        ],
        "error": None,
        "turns_used": 2,
        "wall_seconds": 1.0,
        "tokens": TokenTotals(input=100, output=50),
        "sim_tokens": TokenTotals(input=10, output=5),
    }
    defaults.update(overrides)
    return Outcome.model_validate(defaults)


def test_record_round_trips_through_rows(store: BatchStore) -> None:
    outcome = _outcome(tier="regression")
    store.record(
        "b1",
        outcome,
        "key-1",
        2,
        judges={"fidelity": {"leaked": "no"}},
        cost_eur=1.5,
        at=T0,
    )

    [row] = store.rows("b1")

    assert row.case_name == "case"
    assert row.kind == "concept"
    assert row.tier == "regression"
    assert row.trial_index == 2
    assert row.trial_key == "key-1"
    assert row.interview == "b1-case"
    assert row.status == "complete"
    assert row.passed is True
    assert row.reused is False
    assert row.cost_eur == 1.5
    assert row.tokens == TokenTotals(input=100, output=50)
    assert row.sim_tokens == TokenTotals(input=10, output=5)
    assert row.expectations == outcome.expectations
    assert row.judges == {"fidelity": {"leaked": "no"}}
    assert row.recorded_at == T0


def test_a_none_passed_and_cost_stay_none(store: BatchStore) -> None:
    store.record("b1", _outcome(status="infra", passed=None), "k", 0)

    [row] = store.rows("b1")

    assert row.passed is None
    assert row.cost_eur is None


def test_rows_are_per_batch_and_recording_again_replaces(store: BatchStore) -> None:
    store.record("b1", _outcome(), "k", 0)
    store.record("b1", _outcome(status="stalled", passed=False), "k", 0)
    store.record("b2", _outcome(name="b2-case", batch="b2"), "k", 0)

    assert [r.status for r in store.rows("b1")] == ["stalled"]
    assert len(store.rows("b2")) == 1


def test_find_trial_window_edges(store: BatchStore) -> None:
    store.record("b1", _outcome(), "k", 0, at=T0)

    assert store.find_trial("k", T0) is not None
    assert store.find_trial("k", T0 + timedelta(microseconds=1)) is None
    assert store.find_trial("k", T0 - timedelta(days=7)) is not None
    assert store.find_trial("other", T0 - timedelta(days=7)) is None


def test_find_trial_skips_infra_and_takes_the_newest(store: BatchStore) -> None:
    store.record("b1", _outcome(name="old"), "k", 0, at=T0)
    store.record(
        "b2", _outcome(name="mid", status="stalled"), "k", 0, at=T0 + timedelta(1)
    )
    store.record(
        "b3",
        _outcome(name="new", status="infra", passed=None),
        "k",
        0,
        at=T0 + timedelta(2),
    )

    found = store.find_trial("k", T0)

    assert found is not None
    assert found.interview == "mid"


def test_find_trial_skips_cap_skipped_budget_trials(store: BatchStore) -> None:
    store.record(
        "b1", _outcome(status="budget", passed=None), "k", 0, at=T0 + timedelta(1)
    )

    assert store.find_trial("k", T0) is None


def test_a_reused_interview_points_at_the_trial(store: BatchStore) -> None:
    store.record("b1", _outcome(), "k", 0, at=T0)
    found = store.find_trial("k", T0)
    assert found is not None

    store.record_reused("b2", "b2-case", found)

    [row] = store.rows("b2")
    assert row.reused is True
    assert row.trial_id == found.trial_id
    assert row.interview == "b2-case"
    assert row.origin_batch == "b1"
    assert row.status == "complete"
    # A reuse is never itself the thing a later reuse points at.
    again = store.find_trial("k", T0)
    assert again is not None
    assert again.interview == "b1-case"


def test_re_recording_a_batch_with_reuse_keeps_its_own_trial(
    store: BatchStore,
) -> None:
    store.record("b1", _outcome(), "k", 0, at=T0)
    found = store.find_trial("k", T0)
    assert found is not None

    store.record_reused("b1", "b1-case", found)

    [row] = store.rows("b1")
    assert row.reused is False
    assert row.trial_id == found.trial_id
    assert row.status == "complete"
    # The trial stays findable for later reuse.
    assert store.find_trial("k", T0) is not None


def test_re_running_a_batch_keeps_the_trial_another_batch_reused(
    store: BatchStore,
) -> None:
    store.record("b1", _outcome(), "k", 0, at=T0)
    found = store.find_trial("k", T0)
    assert found is not None
    store.record_reused("b2", "b2-case", found)

    store.record("b1", _outcome(status="stalled", passed=False), "k", 0, at=T0)

    [reused] = store.rows("b2")
    assert reused.trial_id == found.trial_id
    assert reused.status == "complete"
    assert [r.status for r in store.rows("b1")] == ["stalled"]


def test_membership_maps_sessions_and_skips_reuses(store: BatchStore) -> None:
    outcome = _outcome(status="stalled")
    store.record("b1", outcome, "k", 0, at=T0)
    found = store.find_trial("k", T0)
    assert found is not None
    store.record_reused("b2", "b2-case", found)

    membership = store.membership()

    assert list(membership) == [str(outcome.session_id)]
    member = membership[str(outcome.session_id)]
    assert (member.batch, member.interview, member.status) == (
        "b1",
        "b1-case",
        "stalled",
    )


def test_a_batch_is_started_and_finished(store: BatchStore) -> None:
    manifest = BatchManifest(batch="b1", started_at=T0)
    store.start_batch(manifest)
    store.finish_batch("b1", T0 + timedelta(hours=1))

    row = store._conn.execute("SELECT * FROM batches").fetchone()
    assert row["batch"] == "b1"
    assert row["finished_at"] is not None
    assert BatchManifest.model_validate_json(row["manifest"]) == manifest


def test_expired_interviews_and_mark_deleted(store: BatchStore) -> None:
    old = _outcome(name="b1-old", key="old")
    fresh = _outcome(name="b1-fresh", key="fresh")
    gone = _outcome(name="b1-gone", key="gone")
    nothing = _outcome(name="b1-none", key="none", session_id=None, project_id=None)
    store.record("b1", old, "k-old", 0, at=T0)
    store.record("b1", fresh, "k-fresh", 0, at=T0 + timedelta(days=10))
    store.record("b1", gone, "k-gone", 0, at=T0)
    store.record("b1", nothing, "k-none", 0, at=T0)
    [orig] = [r for r in store.rows("b1") if r.interview == "b1-old"]
    store.record_reused("b2", "b2-old", orig)
    store.mark_deleted("b1", "b1-gone", T0 + timedelta(days=1))

    expired = store.expired_interviews(T0 + timedelta(days=5))

    assert [(r.batch, r.interview) for r in expired] == [("b1", "b1-old")]


def test_record_keeps_judge_tokens_and_cost_parts(store: BatchStore) -> None:
    outcome = _outcome()
    parts = CostParts(assistant=1.0, judge=0.5)
    store.record(
        "b1",
        outcome,
        None,
        0,
        judge_tokens=TokenTotals(input=7, output=8),
        cost_parts=parts,
        at=T0,
    )
    [row] = store.rows("b1")
    assert row.judge_tokens == TokenTotals(input=7, output=8)
    assert row.cost_parts == parts
