"""One retrieval trial: a fresh session, the question, the score and the evidence."""

from __future__ import annotations

import json
import time
from typing import TYPE_CHECKING, Any
from uuid import UUID

from testbench.client import AppError, TokenTotals, TurnResult, TurnTimeout, text_of
from testbench.evals.base import TurnErroredTwiceError
from testbench.evals.grading import passed
from testbench.evals.outcome import Outcome, TurnRecord, write_outcome, write_turns
from testbench.evals.retrieval.score import expectations, score_case

if TYPE_CHECKING:
    from pathlib import Path

    from testbench.client import AppClient
    from testbench.evals.retrieval.gold import GoldCase, GoldSet
    from testbench.evals.retrieval.judge import AnswerJudge


def retrieval_trial_name(batch: str, case_id: str, suffix: str = "") -> str:
    return f"{batch}-retrieval-{case_id}{suffix}"


async def _send(client: AppClient, session_id: UUID, question: str) -> TurnResult:
    """Send the question, resending once on an errored turn."""
    turn = await client.send(session_id, question)
    if turn.status == "error":
        turn = await client.send(session_id, question)
        if turn.status == "error":
            msg = "the turn errored twice"
            raise TurnErroredTwiceError(msg)
    return turn


def _parts_of(rows: list[dict[str, Any]], turn: TurnResult) -> list[dict[str, Any]]:
    """The stored parts of the turn's assistant row."""
    for row in rows:
        if str(row["id"]) == str(turn.message_id):
            parts: list[dict[str, Any]] = row.get("parts", {}).get("parts", [])
            return parts
    return []


def _outcome(  # noqa: PLR0913 - the fields every outcome fixes
    name: str,
    case: GoldCase,
    *,
    model: str | None,
    project_id: UUID,
    session_id: UUID | None,
    status: str,
    wall: float,
    error: str | None = None,
    tokens: TokenTotals | None = None,
) -> Outcome:
    return Outcome(
        name=name,
        batch=name.split("-retrieval-", maxsplit=1)[0],
        kind="retrieval",
        tier=case.tier,
        key=case.id,
        assistant_model=model,
        session_id=session_id,
        project_id=project_id,
        status=status,
        error=error,
        turns_used=1,
        wall_seconds=wall,
        tokens=tokens or TokenTotals(),
        sim_tokens=TokenTotals(),
    )


def _start(out_dir: Path, case: GoldCase) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "case.json").write_text(case.model_dump_json(indent=2) + "\n")


async def run_case(
    client: AppClient,
    project_id: UUID,
    case: GoldCase,
    gold: GoldSet,
    judge: AnswerJudge | None,
    out_dir: Path,
    *,
    model: str | None,
) -> Outcome:
    """Run one gold case in a fresh session named after `out_dir`, write its
    evidence there and return the outcome."""
    name = out_dir.name
    _start(out_dir, case)
    started = time.monotonic()
    session_id: UUID | None = None
    try:
        row = await client.create_session(project_id, name, model=model)
        session_id = UUID(str(row["id"]))
        turn = await _send(client, session_id, case.question)
        rows = await client.messages(session_id)
    except (TurnErroredTwiceError, TurnTimeout, AppError) as exc:
        outcome = _outcome(
            name,
            case,
            model=model,
            project_id=project_id,
            session_id=session_id,
            status="infra",
            wall=round(time.monotonic() - started, 2),
            error=repr(exc),
        )
        write_outcome(out_dir, outcome)
        return outcome
    wall = round(time.monotonic() - started, 2)
    parts = _parts_of(rows, turn)
    (out_dir / "parts.json").write_text(json.dumps(parts, indent=2) + "\n")
    answer = text_of(parts) or turn.text
    score = score_case(case, gold, parts, answer, wall)
    if judge is not None:
        score.answer = await judge.judge(case, answer)
    results = expectations(score)
    outcome = _outcome(
        name,
        case,
        model=model,
        project_id=project_id,
        session_id=session_id,
        status="complete",
        wall=wall,
        tokens=turn.tokens,
    )
    outcome.retrieval = score
    outcome.expectations = results
    outcome.passed = passed(outcome.status, results)
    write_outcome(out_dir, outcome)
    write_turns(
        out_dir,
        [
            TurnRecord(
                index=1,
                user=case.question,
                text=answer,
                status=turn.status,
                tool_calls=turn.calls,
                tokens=turn.tokens,
                seconds=wall,
            )
        ],
    )
    return outcome
