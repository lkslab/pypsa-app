"""The retrieval runner and `evals retrieval` over FakeApp and a stubbed judge."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import pytest

import testbench.evals.retrieval.cli as retrieval_cli
from testbench.batches import BatchStore
from testbench.cli import main
from testbench.client import AppClient
from testbench.config import BenchConfig
from testbench.evals.retrieval.gold import GoldCase, GoldError, GoldSet
from testbench.evals.retrieval.judge import AnswerJudge
from testbench.triggers import Settings, TriggerStore
from tests.conftest import answer_model
from tests.fake_app import FakeApp, FakeTurn

if TYPE_CHECKING:
    from pathlib import Path

ANCHOR = "abc1234def"
GOLD = GoldSet(
    model="pypsa-eur",
    digest="gold-digest",
    cases=[
        GoldCase(
            id="reg-case",
            model="pypsa-eur",
            kind="lookup",
            tier="regression",
            question="What does topic a say?",
            cards=["topics/a"],
        ),
        GoldCase(
            id="cap-case",
            model="pypsa-eur",
            kind="lookup",
            tier="capability",
            question="What does topic b say?",
            cards=["topics/b"],
        ),
    ],
    cards={"topics/a": ANCHOR, "topics/b": ANCHOR},
)


def _config() -> BenchConfig:
    return BenchConfig(
        app_url="http://test",
        app_user=None,
        app_email=None,
        app_password=None,
        assistant_model="answerer",
        judge_model="judge",
    )


def _open(topic: str, *, cite: bool = True) -> FakeTurn:
    """A turn that opens `topic` and cites it (or not)."""
    cited = f" [topics/{topic}@{ANCHOR}]" if cite else ""
    return FakeTurn(
        text="",
        parts=[
            {
                "type": "tool-call",
                "id": str(uuid4()),
                "name": "get_topic_card",
                "args": {"topic_id": topic},
                "summary": "",
            },
            {"type": "text", "text": f"Topic {topic} says so.{cited}"},
        ],
    )


def _no_open() -> FakeTurn:
    return FakeTurn(text="I do not know.")


@pytest.fixture(autouse=True)
def _stubs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(retrieval_cli, "load_gold", lambda *_a, **_k: GOLD)
    monkeypatch.setattr(
        retrieval_cli,
        "new_judge",
        lambda config: AnswerJudge(config, model=answer_model("pass")),
    )


def _run(
    tmp_path: Path,
    fake: FakeApp,
    *argv: str,
    judge: str = "judge",
) -> int:
    config = _config()
    client = AppClient(config, transport=fake.transport)
    return main(
        [
            "evals",
            "retrieval",
            "--batch",
            "b1",
            "--results",
            str(tmp_path),
            "--workers",
            "1",
            "--assistant-model",
            "answerer",
            "--judge-model",
            judge,
            *argv,
        ],
        client=client,
    )


def _script(fake: FakeApp, turns: list[FakeTurn]) -> list[UUID]:
    ids = [uuid4() for _ in turns]
    for sid, turn in zip(ids, turns, strict=True):
        fake.queue_session_id(sid)
        fake.script(sid, [turn])
    return ids


def test_two_case_batch_writes_evidence_manifest_and_store_rows(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    _script(fake, [_open("a"), _open("b")])

    rc = _run(tmp_path, fake, "--tier", "all")

    assert rc == 0
    batch = tmp_path / "b1"
    trial = batch / "b1-retrieval-reg-case"
    outcome = json.loads((trial / "outcome.json").read_text())
    assert outcome["kind"] == "retrieval"
    assert outcome["status"] == "complete"
    assert outcome["passed"] is True
    assert outcome["retrieval"]["recall"] == 1.0
    assert json.loads((trial / "case.json").read_text())["id"] == "reg-case"
    parts: list[dict[str, Any]] = json.loads((trial / "parts.json").read_text())
    assert parts[0]["name"] == "get_topic_card"
    assert len((trial / "dialog.jsonl").read_text().splitlines()) == 1
    manifest = json.loads((batch / "manifest.json").read_text())
    assert manifest["gold_digest"] == "gold-digest"
    assert manifest["gold_model"] == "pypsa-eur"
    for name in ("summary.json", "digest.md", "index.html"):
        assert (batch / name).is_file()

    store = BatchStore(_config().db_path)
    rows = store.rows("b1")
    store.close()
    assert {r.case_name for r in rows} == {"reg-case", "cap-case"}
    assert {r.kind for r in rows} == {"retrieval"}
    assert all(r.retrieval is not None for r in rows)
    assert rows[0].judges["answer"]["verdict"] == "pass"


def test_gold_error_is_a_config_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*_a: object, **_k: object) -> GoldSet:
        raise GoldError("gold/topics/bad: topics/nope")

    monkeypatch.setattr(retrieval_cli, "load_gold", broken)
    assert _run(tmp_path, FakeApp()) == 2
    assert "gold/topics/bad: topics/nope" in capsys.readouterr().err


def test_failing_regression_case_exits_1_and_digest_lists_it(tmp_path: Path) -> None:
    TriggerStore(_config().db_path).put_settings(
        Settings(k=1, threshold=1.0), _config().priced_models()
    )
    fake = FakeApp()
    _script(fake, [_no_open()])

    assert _run(tmp_path, fake) == 1

    digest = (tmp_path / "b1" / "digest.md").read_text()
    row = next(line for line in digest.splitlines() if "reg-case" in line)
    assert "cards" in row


def test_capability_only_failure_exits_0(tmp_path: Path) -> None:
    fake = FakeApp()
    _script(fake, [_open("a"), _no_open()])

    assert _run(tmp_path, fake, "--tier", "all") == 0
    outcome = json.loads(
        (tmp_path / "b1" / "b1-retrieval-cap-case" / "outcome.json").read_text()
    )
    assert outcome["passed"] is False


def test_judge_on_the_answerers_model_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, FakeApp(), judge="answerer") == 2
    assert "different model" in capsys.readouterr().err


def test_no_judge_skips_the_model_check_and_the_verdict(tmp_path: Path) -> None:
    fake = FakeApp()
    _script(fake, [_open("a")])
    assert _run(tmp_path, fake, "--no-judge", judge="answerer") == 0
    outcome = json.loads(
        (tmp_path / "b1" / "b1-retrieval-reg-case" / "outcome.json").read_text()
    )
    assert outcome["retrieval"]["answer"] is None


def test_erroring_turn_is_infra(tmp_path: Path) -> None:
    fake = FakeApp()
    sid = uuid4()
    fake.queue_session_id(sid)
    fake.script(
        sid,
        [FakeTurn(text="", status="error"), FakeTurn(text="", status="error")],
    )

    assert _run(tmp_path, fake) == 0
    outcome = json.loads(
        (tmp_path / "b1" / "b1-retrieval-reg-case" / "outcome.json").read_text()
    )
    assert outcome["status"] == "infra"
    assert outcome["passed"] is None


def test_tier_and_only_select(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = FakeApp()
    _script(fake, [_open("b")])

    assert _run(tmp_path, fake, "--only", "cap-case") == 2
    assert "--tier capability" in capsys.readouterr().err
    assert _run(tmp_path, fake, "--tier", "capability", "--only", "cap-case") == 0
    names = {p.name for p in (tmp_path / "b1").iterdir() if p.is_dir()}
    assert "b1-retrieval-cap-case" in names
    assert "b1-retrieval-reg-case" not in names
