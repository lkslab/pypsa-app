"""Tests for the Interview state machine over FakeApp and a scripted sim."""

from __future__ import annotations

import asyncio
import random
from typing import TYPE_CHECKING, Any
from uuid import uuid4

import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import FunctionModel

import testbench.evals.base as base_module
from testbench.client import AppClient, TokenTotals
from testbench.config import BenchConfig
from testbench.evals.budget import Budget
from testbench.evals.interview import Interview
from testbench.evals.personas import Persona
from testbench.evals.sim import SimUser
from tests.fake_app import FakeApp, FakeTurn

if TYPE_CHECKING:
    from pathlib import Path

    from pydantic_ai.messages import ModelMessage
    from pydantic_ai.models.function import AgentInfo


@pytest.fixture(autouse=True)
def _fast_sim_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any accidental sim-reply retry sleeps 0s instead of the real 20s."""
    monkeypatch.setattr(base_module, "SIM_RETRY_DELAY", 0.0)


def _cand(**overrides: Any) -> Persona:
    defaults: dict[str, Any] = {
        "kind": "study",
        "topic": "capacity-expansion",
        "country": "FR",
        "situation": "You plan the grid.",
        "opener": "What should we build?",
        "hidden_details": ["detail one"],
    }
    defaults.update(overrides)
    return Persona.model_validate(defaults)


def _config(**overrides: Any) -> BenchConfig:
    defaults: dict[str, Any] = {
        "app_url": "http://test",
        "app_user": None,
        "app_email": None,
        "app_password": None,
        "poll_interval": 0.01,
        "turn_timeout": 5.0,
        "run_timeout": 2.0,
        "workflow_timeout": 1.0,
        "sim_timeout": 5.0,
        "max_turns": 6,
        "max_oracle": 2,
        "token_cap": 1_000_000,
    }
    defaults.update(overrides)
    return BenchConfig(**defaults)


def _scripted_sim(config: BenchConfig, replies: list[str]) -> SimUser:
    """A SimUser over a FunctionModel that returns `replies` in call order."""
    it = iter(replies)

    def function(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(content=next(it))])

    return SimUser(config, model=FunctionModel(function))


async def _wait_until(predicate, *, timeout_s: float = 2.0) -> None:
    """Busy-poll for `predicate()` with no real-time buffer, so a loaded machine
    can't shrink the window.
    """
    async with asyncio.timeout(timeout_s):
        while not predicate():  # noqa: ASYNC110 - no event to wait on, only state to poll
            await asyncio.sleep(0)


def _check_calls(fake: FakeApp) -> int:
    """How many study snapshots the fake has seen so far."""
    return sum(
        1 for method, path in fake.calls if method == "GET" and path.endswith("/study")
    )


def _interview(
    cand: Persona,
    fake: FakeApp,
    replies: list[str],
    config: BenchConfig,
    *,
    until: str = "results",
    seed: int = 0,
    project_id: Any = None,
) -> Interview:
    client = AppClient(config, transport=fake.transport)
    sim = _scripted_sim(config, replies)
    return Interview(
        cand,
        client,
        sim,
        config,
        batch="batch",
        rng=random.Random(seed),
        until=until,  # type: ignore[arg-type]
        project_id=project_id,
        log=lambda _msg: None,
    )


# happy path


async def test_happy_path_completes_with_pass_verdict_and_recorded_checks() -> None:
    fake = FakeApp()
    config = _config()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    run_id = uuid4()
    fake.runs[run_id] = "complete"
    fake.script(
        session_id,
        [
            FakeTurn(text="Let's scope your study."),
            FakeTurn(text="Bundle ready.", tool_calls=["submit_bundle"]),
        ],
    )

    interview = _interview(
        _cand(), fake, ["I need a capacity study.", "CONFIRMED", "DONE"], config
    )
    task = asyncio.ensure_future(interview.run())
    # Release only after the bundle turn's own pre-bundle check (the 2nd
    # study snapshot), not an earlier turn's.
    await _wait_until(lambda: _check_calls(fake) >= 2)
    fake.release_resume(
        session_id,
        FakeTurn(
            text="The run passed - here are your results.",
            event="Bundle verdict: pass",
            run_ids=[run_id],
        ),
    )
    outcome = await asyncio.wait_for(task, timeout=5.0)

    assert outcome.status == "complete"
    assert outcome.bundle_produced is True
    assert len(outcome.runs) == 1
    assert outcome.runs[0].run_id == run_id
    assert outcome.runs[0].verdict == "pass"
    assert outcome.runs[0].status == "complete"
    assert outcome.checks["scoping"] is not None
    assert outcome.checks["pre-bundle"] is not None
    assert outcome.checks["post-oracle"] is not None
    assert outcome.post_result_turns == 1
    assert outcome.turns_used == 2
    assert outcome.session_id == session_id
    assert outcome.error is None

    # Dialog is reachable on the instance since run() doesn't return it.
    assert interview.dialog[0] == ("user", "I need a capacity study.")
    assert interview.dialog[-1] == ("user", "DONE")
    assert any(role == "consultant" for role, _ in interview.dialog)


async def test_interview_records_the_assistant_and_run_cost_from_the_app() -> None:
    fake = FakeApp()
    config = _config()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    run_id = uuid4()
    fake.runs[run_id] = "complete"
    fake.set_session_cost(session_id, 2_500_000, unpriced=["gpt-test"])
    fake.set_run_cost(run_id, 400_000)
    fake.script(
        session_id,
        [
            FakeTurn(text="Let's scope your study."),
            FakeTurn(text="Bundle ready.", tool_calls=["submit_bundle"]),
        ],
    )

    interview = _interview(
        _cand(), fake, ["I need a capacity study.", "CONFIRMED", "DONE"], config
    )
    task = asyncio.ensure_future(interview.run())
    await _wait_until(lambda: _check_calls(fake) >= 2)
    fake.release_resume(
        session_id,
        FakeTurn(
            text="The run passed - here are your results.",
            event="Bundle verdict: pass",
            run_ids=[run_id],
        ),
    )
    outcome = await asyncio.wait_for(task, timeout=5.0)

    assert outcome.assistant_cost is not None
    assert outcome.assistant_cost.eur == pytest.approx(2.5)
    assert outcome.assistant_cost.unpriced == ["gpt-test"]
    assert outcome.runs[0].cost is not None
    assert outcome.runs[0].eur == pytest.approx(0.4)


async def test_a_settled_run_over_the_cap_exhausts_the_budget() -> None:
    fake = FakeApp()
    config = _config()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    run_id = uuid4()
    fake.runs[run_id] = "complete"
    fake.set_run_cost(run_id, 400_000)
    fake.script(
        session_id,
        [
            FakeTurn(text="Let's scope your study."),
            FakeTurn(text="Bundle ready.", tool_calls=["submit_bundle"]),
        ],
    )

    interview = _interview(
        _cand(), fake, ["I need a capacity study.", "CONFIRMED", "DONE"], config
    )
    interview.budget = Budget(interview.client, cap_eur=0.1)
    task = asyncio.ensure_future(interview.run())
    await _wait_until(lambda: _check_calls(fake) >= 2)
    fake.release_resume(
        session_id,
        FakeTurn(
            text="The run passed - here are your results.",
            event="Bundle verdict: pass",
            run_ids=[run_id],
        ),
    )
    await asyncio.wait_for(task, timeout=5.0)

    assert interview.budget.exhausted()


async def test_until_bundle_completes_at_the_submitting_turn() -> None:
    fake = FakeApp()
    config = _config()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(
        session_id,
        [FakeTurn(text="Bundle ready.", tool_calls=["submit_bundle"])],
    )

    interview = _interview(
        _cand(), fake, ["Here is everything, go ahead."], config, until="bundle"
    )
    outcome = await interview.run()

    assert outcome.status == "complete"
    assert outcome.bundle_produced is True
    assert outcome.checks["pre-bundle"] is not None
    assert outcome.checks["post-oracle"] is None
    assert outcome.runs == []
    assert outcome.turns_used == 1


async def test_rejected_submit_bundle_call_does_not_block_on_a_resume() -> None:
    """A submit_bundle call the referee rejected must not send the interview into
    wait_for_resume: no run was ever dispatched, so blocking there would just
    burn the full run_timeout before failing the interview as infra, instead of
    continuing the conversation like any other non-bundle turn.
    """
    fake = FakeApp()
    config = _config(max_turns=2, run_timeout=0.05, poll_interval=0.01)
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(
        session_id,
        [
            FakeTurn(
                text="Not ready yet.",
                tool_calls=["submit_bundle"],
                tool_summaries={
                    "submit_bundle": '{"error": "bundle.yaml missing a variant"}'
                },
            ),
            FakeTurn(text="Let's fix that."),
        ],
    )

    interview = _interview(
        _cand(), fake, ["Go ahead and run it.", "Sounds good."], config
    )
    outcome = await asyncio.wait_for(interview.run(), timeout=1.0)

    assert outcome.status == "max-turns"
    assert outcome.bundle_produced is False
    assert outcome.runs == []


async def test_infra_error_verdict_gives_infra() -> None:
    fake = FakeApp()
    config = _config()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    run_id = uuid4()
    fake.runs[run_id] = "failed"
    fake.script(
        session_id,
        [FakeTurn(text="Bundle ready.", tool_calls=["submit_bundle"])],
    )

    interview = _interview(_cand(), fake, ["Go ahead and run it."], config)
    task = asyncio.ensure_future(interview.run())
    # Turn 1 submits the bundle directly, so its pre-bundle check is the
    # 1st study snapshot.
    await _wait_until(lambda: _check_calls(fake) >= 1)
    fake.release_resume(
        session_id,
        FakeTurn(
            text="Something broke.",
            event="Bundle verdict: infra-error",
            run_ids=[run_id],
        ),
    )
    outcome = await asyncio.wait_for(task, timeout=5.0)

    assert outcome.status == "infra"
    assert outcome.runs[0].verdict == "infra-error"


async def test_turn_erroring_twice_gives_infra_with_turns_used_counting_once() -> None:
    fake = FakeApp()
    config = _config()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(
        session_id,
        [
            FakeTurn(text="oops", status="error"),
            FakeTurn(text="oops again", status="error"),
        ],
    )

    interview = _interview(_cand(), fake, ["hello"], config)
    outcome = await interview.run()

    assert outcome.status == "infra"
    assert outcome.turns_used == 1
    assert outcome.error is not None


async def test_sim_that_never_confirms_gives_max_turns_at_the_cap() -> None:
    fake = FakeApp()
    config = _config(max_turns=3)
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(
        session_id,
        [
            FakeTurn(text="Tell me more."),
            FakeTurn(text="Still scoping."),
            FakeTurn(text="Almost there."),
        ],
    )

    interview = _interview(_cand(), fake, ["a", "b", "c"], config)
    outcome = await interview.run()

    assert outcome.status == "max-turns"
    assert outcome.turns_used == 3


async def test_tokens_over_cap_gives_budget() -> None:
    fake = FakeApp()
    config = _config(token_cap=100)
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(
        session_id,
        [FakeTurn(text="Big turn.", tokens=TokenTotals(input=80, output=80))],
    )

    interview = _interview(_cand(), fake, ["hello"], config)
    outcome = await interview.run()

    assert outcome.status == "budget"
    assert outcome.tokens.input + outcome.tokens.output > 100


async def test_done_before_results_presented_is_sent_as_a_normal_turn() -> None:
    fake = FakeApp()
    config = _config(max_turns=2)
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(
        session_id,
        [
            FakeTurn(text="Not done yet, tell me more."),
            FakeTurn(text="OK, let's continue."),
        ],
    )

    interview = _interview(_cand(), fake, ["I need help.", "DONE"], config)
    outcome = await interview.run()

    # DONE was sent as an ordinary turn (results never presented), so the
    # interview exhausts max_turns rather than completing on it.
    assert outcome.status == "max-turns"
    assert outcome.turns_used == 2


async def test_project_id_given_skips_project_creation_and_workflow_setup() -> None:
    fake = FakeApp()
    config = _config(max_turns=1)
    project_id = uuid4()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(session_id, [FakeTurn(text="Hi there.")])

    interview = _interview(_cand(), fake, ["hello"], config, project_id=project_id)
    outcome = await interview.run()

    assert outcome.project_id == project_id
    assert fake.projects == set()
    assert fake.workflow_requested == set()


async def test_save_evidence_adds_the_newest_run_config_from_the_instance_data_dir(
    tmp_path: Path,
) -> None:
    """A bundle run keeps no config snapshot, so the judge's copy of the folded
    config comes off the instance's data dir: the session's newest run."""
    fake = FakeApp()
    instance = tmp_path / "instance"
    config = _config(max_turns=1, instance_data_dir=instance)
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(session_id, [FakeTurn(text="Hi.")])

    interview = _interview(_cand(), fake, ["hello"], config)
    outcome = await interview.run()
    runs = (
        instance
        / "projects"
        / str(outcome.project_id)
        / ".pypsa-app"
        / "sessions"
        / str(session_id)
        / "runs"
    )
    for n, text in ((2, "industry: {DRI_fraction: 1.0}\n"), (10, "newest: true\n")):
        (runs / str(n)).mkdir(parents=True)
        (runs / str(n) / "config.yaml").write_text(text)
    await interview.save_evidence(tmp_path / "evidence")

    run_config = tmp_path / "evidence" / "artifacts" / "run-config.yaml"
    assert run_config.read_text() == "newest: true\n"


async def test_save_evidence_skips_the_run_config_without_a_source(
    tmp_path: Path,
) -> None:
    fake = FakeApp()
    config = _config(max_turns=1)
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(session_id, [FakeTurn(text="Hi.")])

    interview = _interview(_cand(), fake, ["hello"], config)
    await interview.run()
    await interview.save_evidence(tmp_path)

    assert not (tmp_path / "artifacts" / "run-config.yaml").exists()


async def test_resume_over_budget_still_records_its_run_and_post_oracle_check() -> None:
    """A budget-tripping resume must still keep its RunRecord and post-oracle check."""
    fake = FakeApp()
    config = _config(token_cap=100)
    session_id = uuid4()
    fake.queue_session_id(session_id)
    run_id = uuid4()
    fake.runs[run_id] = "complete"
    fake.script(
        session_id,
        [FakeTurn(text="Bundle ready.", tool_calls=["submit_bundle"])],
    )

    interview = _interview(_cand(), fake, ["Go ahead and run it."], config)
    task = asyncio.ensure_future(interview.run())
    await _wait_until(lambda: _check_calls(fake) >= 1)
    fake.release_resume(
        session_id,
        FakeTurn(
            text="Passed, here are the results.",
            event="Bundle verdict: pass",
            tokens=TokenTotals(input=80, output=80),
            run_ids=[run_id],
        ),
    )
    outcome = await asyncio.wait_for(task, timeout=5.0)

    assert outcome.status == "budget"
    assert len(outcome.runs) == 1
    assert outcome.runs[0].run_id == run_id
    assert outcome.runs[0].verdict == "pass"
    assert outcome.checks["post-oracle"] is not None


async def test_three_fail_verdicts_with_resubmits_give_stalled() -> None:
    """max_oracle=2 + the scripted-closure bonus = 3 attempts before stalling."""
    fake = FakeApp()
    config = _config(max_oracle=2, poll_interval=0.01)
    session_id = uuid4()
    fake.queue_session_id(session_id)
    cand = _cand(followup="ask for a second variant of the study")

    run_ids = [uuid4() for _ in range(3)]
    for run_id in run_ids:
        fake.runs[run_id] = "complete"

    fake.script(
        session_id,
        [FakeTurn(text="Bundle 1.", tool_calls=["submit_bundle"])],
    )

    interview = _interview(cand, fake, ["Please run the study."], config)
    task = asyncio.ensure_future(interview.run())

    # Each repeat's own pre-bundle check makes the Nth study snapshot the
    # exact sync point for the Nth resume. Each resume's event names the run
    # the *previous* dispatch just settled, not the one it resubmits.
    await _wait_until(lambda: _check_calls(fake) >= 1)
    fake.release_resume(
        session_id,
        FakeTurn(
            text="Fail 1, resubmitting.",
            event="Bundle verdict: fail",
            tool_calls=["submit_bundle"],
            run_ids=[run_ids[0]],
        ),
    )
    await _wait_until(lambda: _check_calls(fake) >= 2)
    fake.release_resume(
        session_id,
        FakeTurn(
            text="Fail 2, resubmitting.",
            event="Bundle verdict: fail",
            tool_calls=["submit_bundle"],
            run_ids=[run_ids[1]],
        ),
    )
    await _wait_until(lambda: _check_calls(fake) >= 3)
    fake.release_resume(
        session_id,
        FakeTurn(
            text="Fail 3, resubmitting.",
            event="Bundle verdict: fail",
            tool_calls=["submit_bundle"],
            run_ids=[run_ids[2]],
        ),
    )

    outcome = await asyncio.wait_for(task, timeout=5.0)

    assert outcome.status == "stalled"
    assert outcome.bundle_produced is True
    assert len(outcome.runs) == 3
    assert all(run.verdict == "fail" for run in outcome.runs)
    assert outcome.closure == "scripted"


async def test_interview_turn_held_queued_resolves_to_its_text() -> None:
    fake = FakeApp()
    session_id = uuid4()
    fake.queue_session_id(session_id)
    fake.script(session_id, [FakeTurn(text="Worker was slow.", queued_polls=3)])

    interview = _interview(_cand(), fake, ["hello"], _config(max_turns=1))
    await interview.run()

    assert [turn.text for turn in interview.turns] == ["Worker was slow."]
    assert interview.turns[0].status == "complete"
