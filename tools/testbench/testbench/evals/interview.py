"""The study interview state machine, ported from zygon's Interview.run/loop.

A study persona scopes with the consultant until a bundle is submitted,
then (unless `--until bundle`) waits for the run's verdict event and the
resume turn, through the oracle cap; the shared project, session, turn
bookkeeping and evidence live on `BaseInterview`.
"""

from __future__ import annotations

import json
import re
import time
from typing import TYPE_CHECKING, Literal
from uuid import UUID

import httpx

from testbench.client import BUNDLE_VERDICT_RE, AppError, TokenTotals
from testbench.evals.base import BaseInterview, elapsed, over_budget
from testbench.evals.budget import BudgetExhausted, BudgetWatch
from testbench.evals.outcome import CheckRecord, RunRecord
from testbench.evals.sim import assign_closure, build_persona, is_done

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path
    from random import Random

    from testbench.client import AppClient, CheckResult, TurnResult
    from testbench.config import BenchConfig
    from testbench.evals.budget import Budget
    from testbench.evals.outcome import Outcome, Stage, Status
    from testbench.evals.personas import Persona
    from testbench.evals.sim import SimUser

Until = Literal["bundle", "results"]

_NEEDS_RERUN_CLOSURES = frozenset({"scripted", "rerun-replace", "rerun-compare"})
_SUBMIT_BUNDLE = "submit_bundle"
_RUN_ID_RE = re.compile(r'"run_id":\s*"([0-9a-f-]{36})"')
# The evidence file holding the folded config the latest bundle run executed.
RUN_CONFIG_ARTIFACT = "run-config.yaml"


def _is_bundle_turn(turn: TurnResult) -> bool:
    """True only for a `submit_bundle` call that actually dispatched a run.

    A tool name alone is a poor signal: a call the referee rejected (422,
    surfaced to the model as a retry prompt) or one that hit a transport or
    backend error still shows up in `tool_calls`, but never armed a monitor,
    so treating it as a bundle turn would send the interview into
    `wait_for_resume` to block for the full `run_timeout` on an event that is
    never coming. A dispatched run's summary is the JSON success body
    (`AgentBundleSubmitResponse`, `run_id` within its first 200 characters);
    a rejection's is either a plain retry message or an `{"error": ...}`
    object, neither of which contains that key, so checking for it is a
    reliable in-band signal without a backend change.
    """
    summary = turn.tool_summaries.get(_SUBMIT_BUNDLE)
    return summary is not None and '"run_id"' in summary


def _dispatched_run_id(turn: TurnResult) -> UUID | None:
    """The run a bundle turn dispatched, off its `submit_bundle` summary (the
    JSON success body, or its first 200 characters), so the budget ledger
    can watch the run before the settle event names it."""
    summary = turn.tool_summaries.get(_SUBMIT_BUNDLE) or ""
    try:
        body = json.loads(summary)
    except ValueError:
        body = None
    if isinstance(body, dict) and body.get("run_id"):
        return UUID(str(body["run_id"]))
    match = _RUN_ID_RE.search(summary)
    return UUID(match.group(1)) if match else None


def _check_record(result: CheckResult) -> CheckRecord:
    return CheckRecord(
        passed=result.passed, specs=result.specs, run_prefixes=result.run_prefixes
    )


def _parse_verdict(event_text: str) -> str:
    match = BUNDLE_VERDICT_RE.search(event_text)
    if match is None:
        msg = f"no bundle verdict found in event text: {event_text!r}"
        raise ValueError(msg)
    return match.group(1)


class Interview(BaseInterview):
    """One simulated study interview against a live pypsa-app instance."""

    artifact_names = ("specs.yaml", "bundle.yaml")

    def __init__(  # noqa: PLR0913 - interface-fixed signature
        self,
        cand: Persona,
        client: AppClient,
        sim: SimUser,
        config: BenchConfig,
        *,
        batch: str,
        rng: Random,
        until: Until,
        project_id: UUID | None = None,
        log: Callable[[str], None] = print,
        budget: Budget | None = None,
        suffix: str = "",
    ) -> None:
        super().__init__(
            cand,
            client,
            sim,
            config,
            batch=batch,
            project_id=project_id,
            log=log,
            suffix=suffix,
        )
        self.cand = cand
        self.until = until
        self.budget = budget
        # Drawn once, up front, so it is known for the outcome even if setup
        # fails before the loop starts.
        self.closure, n_explore = assign_closure(cand, rng)
        self._persona_text = build_persona(cand, self.closure, n_explore, cand.voice)
        needs_bonus = self.closure in _NEEDS_RERUN_CLOSURES
        self._max_oracle = config.max_oracle + (1 if needs_bonus else 0)
        # The latest bundle run, whose executed config joins the evidence.
        self._last_run_id: UUID | None = None

    def skipped(self, reason: str) -> Outcome:
        """The outcome of an interview the batch never started (its cap was
        reached before its turn came): status `budget`, nothing else."""
        self.log(f"skipped: {reason}")
        return self._outcome(
            status="budget",
            error=reason,
            turns_used=0,
            bundle_produced=False,
            runs=[],
            checks={"scoping": None, "pre-bundle": None, "post-oracle": None},
            closure=self.closure,
            post_result_turns=0,
            wall_seconds=0.0,
            tokens=TokenTotals(),
            sim_tokens=TokenTotals(),
        )

    async def save_evidence(self, dir: Path) -> None:  # noqa: A002 - interface-fixed name
        await super().save_evidence(dir)
        content = await self._run_config()
        if content is not None:
            artifacts_dir = dir / "artifacts"
            artifacts_dir.mkdir(parents=True, exist_ok=True)
            (artifacts_dir / RUN_CONFIG_ARTIFACT).write_text(content)

    async def _run_config(self) -> str | None:
        """The folded config the latest bundle run executed: the run's own
        snapshot, else the session's newest `runs/<n>/config.yaml` under the
        instance's data dir. The bundle names its methods, and what a method
        sets reaches the run only through this fold."""
        if self._last_run_id is not None:
            try:
                content = await self.client.run_config(self._last_run_id)
            except (AppError, httpx.HTTPError) as exc:
                self.log(f"could not fetch the run config: {exc}")
            else:
                if content is not None:
                    return content
        root = self.config.instance_data_dir
        if root is None or self._project_id is None or self._session_id is None:
            return None
        runs = (
            root
            / "projects"
            / str(self._project_id)
            / ".pypsa-app"
            / "sessions"
            / str(self._session_id)
            / "runs"
        )
        configs = [
            path / "config.yaml"
            for path in (runs.iterdir() if runs.is_dir() else ())
            if path.name.isdigit() and (path / "config.yaml").is_file()
        ]
        if not configs:
            return None
        return max(configs, key=lambda path: int(path.parent.name)).read_text()

    def _budget_watch(self, dispatched: UUID | None) -> BudgetWatch | None:
        """The resume wait's poll hook when the batch keeps a capped ledger:
        tracks the run this turn dispatched and cancels it at the cap."""
        if self.budget is None or self.budget.cap_eur is None:
            return None
        if dispatched is not None:
            self.budget.track(dispatched)
        return BudgetWatch(self.budget, [dispatched] if dispatched else [])

    async def _run_cost(self, run_id: UUID) -> dict[str, float]:
        """A settled run's core-hours and EUR off the ledger, empty without one."""
        if self.budget is None:
            return {}
        self.budget.track(run_id)
        await self.budget.refresh()
        spend = self.budget.run_spend(run_id)
        if spend is None:
            return {}
        return {"core_hours": spend.core_hours, "eur": spend.eur}

    async def run(self) -> Outcome:  # noqa: PLR0912, PLR0915 - the state machine is one flow
        start = time.monotonic()
        status: Status = "max-turns"
        error: str | None = None
        tokens = TokenTotals()
        sim_tokens = TokenTotals()
        runs: list[RunRecord] = []
        checks: dict[Stage, CheckRecord | None] = {
            "scoping": None,
            "pre-bundle": None,
            "post-oracle": None,
        }
        bundle_produced = False
        post_result_turns = 0
        turns_used = 0
        results_presented = False
        oracle_attempts = 0

        try:
            await self.client.login()
            project_id = await self._ensure_project(workflow=True)
            session_id = await self._open_session(project_id)

            for _ in range(self.cand.turn_cap(self.config.max_turns)):
                reply = await self._sim_reply(self.dialog)
                sim_tokens = sim_tokens + reply.tokens
                if results_presented:
                    post_result_turns += 1
                self.dialog.append(("user", reply.text))

                if results_presented and is_done(reply.text):
                    status = "complete"
                    break

                turns_used += 1
                known = await self.client.message_ids(session_id)
                t0 = time.monotonic()
                turn = await self._send_retrying(session_id, reply.text)
                tokens = tokens + turn.tokens
                self._record(turn, user=reply.text, seconds=elapsed(t0))

                if over_budget(tokens, self.config.token_cap):
                    status = "budget"
                    break

                if not _is_bundle_turn(turn):
                    if not bundle_produced:
                        checks["scoping"] = _check_record(
                            await self.client.check(session_id, "scoping")
                        )
                    continue

                # The bundle stage may repeat if a fail verdict's resume turn
                # resubmits a bundle.
                bundle_produced = True
                terminal_status: Status | None = None
                dispatched = _dispatched_run_id(turn)
                self._last_run_id = dispatched or self._last_run_id
                while True:
                    checks["pre-bundle"] = _check_record(
                        await self.client.check(session_id, "pre-bundle")
                    )
                    oracle_attempts += 1
                    if self.until == "bundle":
                        terminal_status = "complete"
                        break
                    if oracle_attempts > self._max_oracle:
                        terminal_status = "stalled"
                        break

                    t0 = time.monotonic()
                    try:
                        (
                            event_text,
                            event_run_ids,
                            resume_turn,
                        ) = await self.client.wait_for_resume(
                            session_id, known, on_poll=self._budget_watch(dispatched)
                        )
                    except BudgetExhausted as exc:
                        self.log(str(exc))
                        terminal_status = "budget"
                        break
                    wall = elapsed(t0)
                    tokens = tokens + resume_turn.tokens
                    self._record(resume_turn, user=None, seconds=wall, event=event_text)

                    # The settle event names the run(s) it reports on. The
                    # dispatching turn itself carries no run-ref.
                    # The budget check runs after this, so it never drops a
                    # completed oracle run from the record.
                    verdict = _parse_verdict(event_text)
                    for run_id in event_run_ids:
                        self._last_run_id = run_id
                        run_status = await self.client.run_status(run_id)
                        runs.append(
                            RunRecord(
                                run_id=run_id,
                                status=run_status,
                                verdict=verdict,
                                wall_seconds=wall,
                                **await self._run_cost(run_id),
                            )
                        )
                    if verdict == "pass":
                        checks["post-oracle"] = _check_record(
                            await self.client.check(session_id, "post-oracle")
                        )
                        results_presented = True

                    if over_budget(tokens, self.config.token_cap):
                        terminal_status = "budget"
                        break
                    if verdict == "pass":
                        break
                    if verdict == "infra-error":
                        terminal_status = "infra"
                        break
                    # Only a fail verdict reaches here, continue unless the
                    # resume turn resubmitted a bundle.
                    if not _is_bundle_turn(resume_turn):
                        break
                    dispatched = _dispatched_run_id(resume_turn)
                    self._last_run_id = dispatched or self._last_run_id
                    known = await self.client.message_ids(session_id)

                if terminal_status is not None:
                    status = terminal_status
                    break
            # Falling out of the loop without a break leaves status at its
            # initial max-turns value.
        except Exception as exc:  # noqa: BLE001 - recorded as infra, never raised
            status, error = "infra", repr(exc)

        await self._fetch_project_report()
        return self._outcome(
            status=status,
            error=error,
            turns_used=turns_used,
            bundle_produced=bundle_produced,
            runs=runs,
            run_dispatched=self._last_run_id is not None,
            checks=checks,
            closure=self.closure,
            post_result_turns=post_result_turns,
            wall_seconds=elapsed(start),
            tokens=tokens,
            sim_tokens=sim_tokens,
        )
