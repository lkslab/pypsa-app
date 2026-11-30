"""The comparison report over hand-built rows of two fixture batches."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

import testbench.evals.retrieval.cli as retrieval_cli
from testbench.batches import BatchStore, TrialRow
from testbench.cli import main
from testbench.client import TokenTotals
from testbench.config import BenchConfig
from testbench.evals.outcome import ExpectationResult
from testbench.evals.report import BatchManifest
from testbench.evals.retrieval.compare import build_comparison
from testbench.evals.retrieval.score import AnswerVerdict, RetrievalScore

if TYPE_CHECKING:
    import pytest

_T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _manifest(batch: str, **kw: str | None) -> BatchManifest:
    fields = {
        "app_commit": "abc123",
        "assistant_model": "asst-1",
        "gold_digest": "gold-1",
        **kw,
    }
    return BatchManifest(batch=batch, started_at=_T0, **fields)  # type: ignore[arg-type]


def _row(
    batch: str,
    case: str,
    index: int,
    *,
    recall: float = 1.0,
    passed: bool = True,
    tokens: int = 1000,
    tier: str = "regression",
    cited: bool = True,
    verdict: str = "pass",
) -> TrialRow:
    score = RetrievalScore(
        case_id=case,
        case_kind="lookup",
        tier=tier,
        opened=[],
        recall=recall,
        precision=1.0,
        must_not_hits=[],
        enumerated=False,
        citations=[],
        ghost_citations=[],
        uncited_fact_cards=[],
        missing_units=[],
        tool_calls=2,
        card_batches=[],
        wall_seconds=10.0,
        answer=AnswerVerdict(
            verdict=verdict,  # type: ignore[arg-type]
            reason="r",
            judge_model="j",
        ),
    )
    return TrialRow(
        batch=batch,
        interview=f"{case}-{index}",
        case_name=case,
        kind="retrieval",
        tier=tier,
        trial_index=index,
        trial_id=f"{case}-{index}",
        trial_key=None,
        origin_batch=batch,
        recorded_at=_T0,
        status="complete",
        passed=passed,
        expectations=[
            ExpectationResult(
                name="citations",
                expected="x",
                observed="y",
                result="pass" if cited else "fail",
            )
        ],
        tokens=TokenTotals(input=tokens - 100, output=100),
        retrieval=score,
    )


def _batch(
    name: str, per_case: dict[str, list[dict[str, object]]], **kw: str | None
) -> tuple[BatchManifest, list[TrialRow]]:
    rows = [
        _row(name, case, i, **opts)  # type: ignore[arg-type]
        for case, trials in per_case.items()
        for i, opts in enumerate(trials)
    ]
    return _manifest(name, **kw), rows


def _stable(recall: float, **extra: object) -> dict[str, list[dict[str, object]]]:
    return {c: [{"recall": recall, **extra}] * 3 for c in ("c1", "c2", "c3", "c4")}


def test_lift_on_a_stable_aa_clears_and_adopts() -> None:
    base = _batch("base", _stable(0.8))
    cand = _batch("cand", _stable(0.9))
    text = build_comparison(base, cand, None)
    assert "recall mean" in text
    assert "+0.10" in text
    assert "| yes |" in text
    assert text.rstrip().splitlines()[-1].startswith("adopt: yes")


def test_delta_inside_the_floor_does_not_clear() -> None:
    noisy = {
        c: [{"recall": 0.2}, {"recall": 1.0}, {"recall": 0.6}]
        for c in ("c1", "c2", "c3", "c4")
    }
    base = _batch("base", noisy)
    cand = _batch(
        "cand",
        {c: [{"recall": 0.7}, {"recall": 0.7}, {"recall": 0.7}] for c in noisy},
    )
    text = build_comparison(base, cand, None)
    assert "| no |" in text
    assert text.rstrip().splitlines()[-1].startswith("adopt: no")


def test_no_repeats_shows_na_and_clears_nothing() -> None:
    base = _batch("base", {"c1": [{"recall": 0.5}], "c2": [{"recall": 0.5}]})
    cand = _batch("cand", {"c1": [{"recall": 1.0}], "c2": [{"recall": 1.0}]})
    text = build_comparison(base, cand, None)
    assert "n/a" in text
    assert "| yes |" not in text
    assert "adopt: no" in text


def test_gold_digest_or_model_mismatch_warns() -> None:
    base = _batch("base", _stable(0.8))
    cand = _batch("cand", _stable(0.8), gold_digest="gold-2", assistant_model="x")
    text = build_comparison(base, cand, None)
    assert "warning" in text
    assert "gold digest" in text
    assert "assistant model" in text
    assert text.index("abc123") < text.index("asst-1")


def test_cases_in_one_batch_only_are_listed_and_leave_the_tables() -> None:
    base = _batch("base", _stable(0.8))
    cand_cases = {**_stable(0.8), "new-case": [{"recall": 0.0}] * 3}
    text = build_comparison(base, _batch("cand", cand_cases), None)
    assert "new-case" in text
    assert "only in candidate" in text
    assert "| recall mean | 0.80 | 0.80 |" in text


def test_a_token_cut_at_equal_accuracy_adopts() -> None:
    base = _batch("base", _stable(0.8, tokens=1000))
    cand = _batch("cand", _stable(0.8, tokens=650))
    text = build_comparison(base, cand, None)
    assert text.rstrip().splitlines()[-1].startswith("adopt: yes")
    assert "tokens" in text.rstrip().splitlines()[-1]


def test_an_accuracy_drop_beyond_the_floor_blocks_adoption() -> None:
    base = _batch("base", _stable(0.9, tokens=1000))
    cand = _batch("cand", _stable(0.5, tokens=500))
    text = build_comparison(base, cand, None)
    assert text.rstrip().splitlines()[-1].startswith("adopt: no")


def test_explicit_aa_supplies_the_floor() -> None:
    base = _batch("base", {c: [{"recall": 0.8}] for c in ("c1", "c2")})
    cand = _batch("cand", {c: [{"recall": 0.9}] for c in ("c1", "c2")})
    aa = _batch("aa", _stable(0.8))
    text = build_comparison(base, cand, aa)
    assert "adopt: yes" in text


class _Store:
    def __init__(self, batches: dict[str, tuple[BatchManifest, list[TrialRow]]]):
        self._batches = batches

    def manifest(self, batch: str) -> BatchManifest | None:
        held = self._batches.get(batch)
        return held[0] if held else None

    def rows(self, batch: str) -> list[TrialRow]:
        return self._batches[batch][1]

    def close(self) -> None:
        pass


def test_compare_cli_prints_and_writes_the_report(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    held = {"base": _batch("base", _stable(0.8)), "cand": _batch("cand", _stable(0.9))}
    monkeypatch.setattr(retrieval_cli, "BatchStore", lambda _path: _Store(held))
    monkeypatch.setattr(
        retrieval_cli.main_cli,
        "_load_config",
        lambda: BenchConfig(app_url="http://test", data_dir=tmp_path),
    )
    code = main(["evals", "compare", "base", "cand", "--results", str(tmp_path)])
    out = capsys.readouterr().out
    assert code == 0
    assert "adopt: yes" in out
    assert (tmp_path / "cand" / "compare-base.md").read_text() == out


def test_compare_cli_reports_an_unknown_batch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(retrieval_cli, "BatchStore", lambda _path: _Store({}))
    monkeypatch.setattr(
        retrieval_cli.main_cli,
        "_load_config",
        lambda: BenchConfig(app_url="http://test", data_dir=tmp_path),
    )
    code = main(["evals", "compare", "nope", "cand", "--results", str(tmp_path)])
    assert code != 0
    assert "nope" in capsys.readouterr().err


def test_batch_store_manifest_roundtrip() -> None:
    store = BatchStore(Path(":memory:"))
    manifest = _manifest("b1")
    store.start_batch(manifest)
    assert store.manifest("b1") == manifest
    assert store.manifest("missing") is None
    store.close()
