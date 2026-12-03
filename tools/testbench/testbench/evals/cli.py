"""The `testbench evals` subcommand group: `evals list`, `evals run`, `evals browse`."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import random
import socket
import sys
import webbrowser
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

import httpx
from pydantic import ValidationError

from testbench.batches import BatchStore, TrialRow
from testbench.client import AppClient, AppError, TokenTotals
from testbench.config import BenchConfig
from testbench.evals.budget import Budget
from testbench.evals.capability import build_capability_sheet, tile_seeds
from testbench.evals.caps import BatchCaps
from testbench.evals.chat import ChatInterview
from testbench.evals.digest import build as build_digest
from testbench.evals.fidelity import Fidelity, FidelityJudge
from testbench.evals.gate import GateResult, regression_gate
from testbench.evals.grading import grade, observe, passed
from testbench.evals.instance import (
    AppInstance,
    ConsoleInstance,
    app_fingerprint,
    assistant_settings,
    free_port,
    set_wal,
    sim_config,
    sqlite_path,
)
from testbench.evals.interview import Interview
from testbench.evals.metrics import compute_metrics
from testbench.evals.outcome import (
    CapsSummary,
    CostTotals,
    Outcome,
    ReviewScores,
    Summary,
    read_outcomes,
    summarize,
    write_dialog,
    write_outcome,
    write_summary,
    write_turns,
)
from testbench.evals.personas import (
    KINDS,
    draw_variant,
    load_personas,
    pick,
    seed_opener,
)
from testbench.evals.pins import Pins, commit_from_version, resolve_pins, trial_key
from testbench.evals.pricing import ModelPrice, price_outcome
from testbench.evals.report import (
    BatchManifest,
    CommitDrift,
    now,
    read_manifest,
    write_index,
    write_manifest,
)
from testbench.evals.review import (
    Evidence,
    Judge,
    Review,
    load_evidence,
    render_review_md,
)
from testbench.evals.sim import SimUser
from testbench.triggers import Settings, TriggerStore

if TYPE_CHECKING:
    from collections.abc import Callable

    import pydantic_ai.models

    from testbench.evals.base import BaseInterview
    from testbench.evals.interview import Until
    from testbench.evals.personas import Persona

_BATCH_FORMAT = "%Y%m%d-%H%M%S"
_APP_DIR = "app"
_APP_LOG = "app.log"
_CAPABILITY = "capability.md"
_CONSOLE_LOG = "console.log"
_CONFIG_ERROR = 2


@dataclass
class _DriftWatch:
    """The app commit read at pin time and, once seen, the commit it moved to."""

    pinned: str | None = None
    drift: CommitDrift | None = None


@dataclass(frozen=True)
class _Plan:
    """One batch's fixed run settings."""

    batch: str
    seed_prefix: str
    until: Until
    project_id: UUID | None
    results_dir: Path
    workers: int
    study_workers: int
    # Review each interview as it finishes (and post the review into the app).
    review: bool = False
    # Draws per study persona that carries `variants`.
    variants: int = 1
    # The batch's cap on its runs' cost as the app's ledger charged it; None
    # keeps no ledger.
    cap_eur: float | None = None
    # Where each interview is recorded; None records nothing.
    store: BatchStore | None = None
    # With `--reuse`: a trial recorded at or after this is not run again.
    reuse_since: datetime | None = None
    # EUR per million tokens by model, read from the console store at batch start.
    prices: dict[str, ModelPrice] = field(default_factory=dict)
    # The batch's token and EUR caps ledger, shared by every interview.
    caps: BatchCaps = field(default_factory=lambda: BatchCaps(None, None))
    # Shared by every interview: set once when the app commit changes.
    watch: _DriftWatch = field(default_factory=_DriftWatch)


@dataclass(frozen=True)
class _Trial:
    """One run of a persona: the drawn persona, which repeat it is and the
    key it is recorded under."""

    persona: Persona
    index: int
    key: str
    # "" for a single trial, else `-t<index>`.
    suffix: str


def _trials(chosen: list[Persona], pins: Pins, n: int) -> list[_Trial]:
    """Every persona `n` times."""
    return [
        _Trial(
            cand,
            index,
            trial_key(cand, pins, index),
            f"-t{index}" if n > 1 else "",
        )
        for cand in chosen
        for index in range(n)
    ]


def _interview_name(batch: str, cand: Persona, suffix: str = "") -> str:
    """Matches BaseInterview's own name formula, needed to seed its rng before
    the instance exists."""
    return f"{batch}-{cand.name}{suffix}"


def _make_logger(name: str, log_path: Path) -> Callable[[str], None]:
    """A log callback, `name: msg` to stderr and `[timestamp] msg` appended to
    `log_path`, since stderr isn't scoped to one interview like the file is."""

    def log(msg: str) -> None:
        print(f"{name}: {msg}", file=sys.stderr)  # noqa: T201, the CLI's own log channel
        timestamp = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        with log_path.open("a") as fh:
            fh.write(f"[{timestamp}] {msg}\n")

    return log


def _error(msg: str) -> int:
    print(f"config error: {msg}", file=sys.stderr)  # noqa: T201, reported to the operator
    return _CONFIG_ERROR


def _cmd_list(
    args: argparse.Namespace,
    _client: AppClient | None,
    _sim: SimUser | None,
) -> int:
    kinds = args.kind.split(",") if args.kind else None
    try:
        chosen = pick(load_personas(), kinds=kinds)
    except ValueError as exc:
        return _error(str(exc))
    for cand in chosen:
        scripted = "scripted" if cand.followup else "-"
        topic, country = cand.topic or "-", cand.country or "-"
        template = "template" if cand.variants else "-"
        line = f"{cand.kind}\t{cand.key}\t{topic}\t{country}\t{scripted}\t{template}"
        print(line)  # noqa: T201, the list command's output
    if args.variants:
        seed_prefix = str(args.seed) if args.seed is not None else "list"
        for drawn in _draw_variants(chosen, seed_prefix, args.variants):
            if drawn.variant is not None:
                print(f"  {drawn.name}\t{json.dumps(drawn.variant)}")  # noqa: T201, the list command's output
    return 0


def _draw_variants(chosen: list[Persona], seed_prefix: str, n: int) -> list[Persona]:
    """Every template drawn `n` times, each draw its own persona, seeded by
    the batch (or `--seed`), the template's key and the draw's index, so a
    seed replays a night; a persona without `variants` passes through once."""
    drawn: list[Persona] = []
    for cand in chosen:
        if cand.kind != "study" or cand.variants is None:
            drawn.append(cand)
            continue
        for index in range(n):
            rng = random.Random(f"{seed_prefix}-{cand.key}-variant-{index}")  # noqa: S311, deterministic persona draw, not crypto
            drawn.append(draw_variant(cand, rng))
    return drawn


def _build_interview(
    trial: _Trial,
    client: AppClient,
    sim: SimUser,
    config: BenchConfig,
    plan: _Plan,
    budget: Budget | None = None,
) -> BaseInterview:
    cand = trial.persona
    name = _interview_name(plan.batch, cand, trial.suffix)
    interview_dir = plan.results_dir / name
    interview_dir.mkdir(parents=True, exist_ok=True)
    log = _make_logger(name, interview_dir / "driver.log")
    if cand.kind == "study":
        # seed_prefix stands in for batch in both name slots below, so --seed
        # reproduces the same closure regardless of --batch.
        seed_name = _interview_name(plan.seed_prefix, cand, trial.suffix)
        rng = random.Random(f"{plan.seed_prefix}-{seed_name}")  # noqa: S311, deterministic persona draw, not crypto
        return Interview(
            cand,
            client,
            sim,
            config,
            batch=plan.batch,
            rng=rng,
            until=plan.until,
            project_id=plan.project_id,
            log=log,
            budget=budget,
            suffix=trial.suffix,
        )
    return ChatInterview(
        cand,
        client,
        sim,
        config,
        batch=plan.batch,
        project_id=plan.project_id,
        log=log,
        suffix=trial.suffix,
    )


def _review_scores(review: Review) -> ReviewScores:
    mean = sum(review.scores.values()) / len(review.scores) if review.scores else 0.0
    return ReviewScores(goal_met=review.goal_met, mean=round(mean, 2))


def _read_reviews(batch_dir: Path) -> dict[str, ReviewScores]:
    """Every written `review.json` under a batch, by interview name."""
    reviews: dict[str, ReviewScores] = {}
    for path in batch_dir.glob("*/review.json"):
        try:
            review = Review.model_validate(json.loads(path.read_text()))
        except (ValueError, TypeError):
            continue
        reviews[review.interview] = _review_scores(review)
    return reviews


def _read_capability(batch_dir: Path) -> str | None:
    path = batch_dir / _CAPABILITY
    return path.read_text() if path.is_file() else None


async def _review_one(
    judge: Judge,
    interview_dir: Path,
    capability: str | None,
    *,
    client: AppClient | None,
    log: Callable[[str], None],
) -> Review | None:
    """Judge one interview from its evidence files, write review.json/.md
    and, with a client, post the review as a project report (its id lands
    on the outcome). None when the evidence is incomplete."""
    try:
        evidence: Evidence = load_evidence(interview_dir)
    except (OSError, ValueError) as exc:
        log(f"review skipped, evidence unreadable: {exc!r}")
        return None
    review = await judge.review(evidence, capability)
    (interview_dir / "review.json").write_text(review.model_dump_json(indent=2) + "\n")
    markdown = render_review_md(review, evidence)
    (interview_dir / "review.md").write_text(markdown)
    outcome = evidence.outcome
    if client is not None and outcome.project_id is not None:
        title = f"Review: {outcome.name}"
        try:
            if outcome.review_report_id is not None:
                # A re-judge replaces its own report rather than adding one.
                report = await client.update_report(
                    outcome.review_report_id, title, markdown
                )
            else:
                report = await client.create_report(outcome.project_id, title, markdown)
        except AppError as exc:
            log(f"review not posted: {exc}")
        else:
            outcome.review_report_id = UUID(str(report["id"]))
            write_outcome(interview_dir, outcome)
    return review


# Module global so tests can put a scripted model under the fidelity judge.
FIDELITY_MODEL: pydantic_ai.models.Model | None = None


async def _judge_fidelity(
    interview: BaseInterview, outcome: Outcome, interview_dir: Path
) -> Fidelity:
    """Judge the sim user, write `fidelity.json`, and mark any hit `sim-error`."""
    judge = FidelityJudge(sim_config(interview.config), model=FIDELITY_MODEL)
    fidelity = await judge.judge(interview.persona, interview.turns, outcome.name)
    outcome.judge_tokens += fidelity.usage
    (interview_dir / "fidelity.json").write_text(
        fidelity.model_dump_json(indent=2) + "\n"
    )
    if fidelity.hits:
        outcome.status = "sim-error"
        outcome.error = "sim fidelity: " + ", ".join(fidelity.hits)
    return fidelity


async def _persist(
    interview: BaseInterview, outcome: Outcome, interview_dir: Path, plan: _Plan
) -> Fidelity | None:
    """Write every evidence file, then the final outcome with its metrics.

    Returns the fidelity verdicts (None for an `infra` interview), which
    grading reads."""
    (interview_dir / "persona.json").write_text(
        interview.persona.model_dump_json(indent=2) + "\n"
    )
    write_outcome(interview_dir, outcome)
    write_dialog(interview_dir, interview.dialog)
    write_turns(interview_dir, interview.turns)
    await interview.save_evidence(interview_dir)
    report_path = interview_dir / "project_report.md"
    report = report_path.read_text() if report_path.is_file() else None
    outcome.metrics = compute_metrics(
        interview.persona,
        interview.turns,
        done=outcome.status == "complete",
        turn_cap=interview.persona.turn_cap(interview.config.max_turns),
        report_markdown=report,
    )
    fidelity = None
    if outcome.status != "infra" and interview.turns:
        fidelity = await _judge_fidelity(interview, outcome, interview_dir)
        outcome.expectations = grade(
            interview.persona.expect,
            observe(outcome, interview_dir, fidelity),
            plan.until,
        )
    outcome.tier = interview.persona.tier
    outcome.passed = passed(outcome.status, outcome.expectations)
    write_outcome(interview_dir, outcome)
    if plan.review and outcome.status == "infra":
        interview.log("review skipped: the app failed, nothing to judge")
    elif plan.review:
        judge = Judge(sim_config(interview.config))
        review = await _review_one(
            judge,
            interview_dir,
            _read_capability(plan.results_dir),
            client=interview.client,
            log=interview.log,
        )
        if review is not None:
            outcome.review_report_id = Outcome.model_validate(
                json.loads((interview_dir / "outcome.json").read_text())
            ).review_report_id
            outcome.judge_tokens += review.usage
            write_outcome(interview_dir, outcome)
    return fidelity


def _read_judges(interview_dir: Path) -> dict[str, object]:
    """The fidelity verdicts and the review narrative an interview wrote."""
    judges: dict[str, object] = {}
    for key in ("fidelity", "review"):
        path = interview_dir / f"{key}.json"
        if path.is_file():
            judges[key] = json.loads(path.read_text())
    return judges


def _reused_outcome(trial: _Trial, plan: _Plan) -> Outcome | None:
    """Record this trial as a reuse of a recent one and return its outcome,
    or None when it has to run."""
    if plan.store is None or plan.reuse_since is None:
        return None
    found = plan.store.find_trial(trial.key, plan.reuse_since)
    if found is None:
        return None
    name = _interview_name(plan.batch, trial.persona, trial.suffix)
    plan.store.record_reused(plan.batch, name, found)
    return _outcome_of(found, name, plan.batch, trial)


def _outcome_of(found: TrialRow, name: str, batch: str, trial: _Trial) -> Outcome:
    """The batch-facing outcome of a reused trial: its verdict, no new work."""
    return Outcome(
        name=name,
        batch=batch,
        kind=trial.persona.kind,
        tier=trial.persona.tier,
        trial_key=trial.key,
        trial_index=trial.index,
        key=trial.persona.key,
        assistant_model=None,
        session_id=None,
        project_id=None,
        status=found.status,
        passed=found.passed,
        expectations=found.expectations,
        error=None,
        turns_used=0,
        wall_seconds=0.0,
        tokens=TokenTotals(),
        sim_tokens=TokenTotals(),
    )


async def _check_drift(client: AppClient, watch: _DriftWatch) -> None:
    """Record the first commit change seen on the version route. A failed
    read counts as no drift."""
    if watch.drift is not None or watch.pinned is None:
        return
    try:
        seen = commit_from_version((await client.version()).get("version"))
    except (AppError, httpx.HTTPError) as exc:
        print(f"app commit check failed (continuing): {exc!r}", file=sys.stderr)  # noqa: T201, bypasses the file logger
        return
    if seen is not None and seen != watch.pinned and watch.drift is None:
        watch.drift = CommitDrift(pinned=watch.pinned, seen=seen)


async def _run_one(
    trial: _Trial,
    client: AppClient,
    sim: SimUser,
    config: BenchConfig,
    plan: _Plan,
    pins: Pins,
    budget: Budget | None = None,
) -> Outcome:
    reused = _reused_outcome(trial, plan)
    if reused is not None:
        return reused
    interview = _build_interview(trial, client, sim, config, plan, budget)
    interview_dir = plan.results_dir / interview.name
    capped = budget is not None and budget.exhausted()
    crossed = plan.caps.crossed()
    await _check_drift(client, plan.watch)
    if plan.watch.drift is not None:
        outcome = interview.skipped("app commit changed")
        outcome.status = "infra"
    elif isinstance(interview, Interview) and capped:
        outcome = interview.skipped("run cost cap reached before the interview")
    elif crossed is not None:
        outcome = interview.skipped(f"{crossed} cap reached before the interview")
    else:
        outcome = await interview.run()
    outcome.trial_key = trial.key
    outcome.trial_index = trial.index
    if (
        outcome.status != "infra"
        and outcome.assistant_model is not None
        and outcome.assistant_model != pins.assistant_model
    ):
        outcome.status = "infra"
        outcome.error = (
            f"assistant model {outcome.assistant_model} differs from the "
            f"manifest's {pins.assistant_model}"
        )
    try:
        await _persist(interview, outcome, interview_dir, plan)
    except Exception as exc:  # noqa: BLE001, persistence is best-effort, must not sink the batch
        msg = f"{interview.name}: evidence/write step failed (continuing): {exc!r}"
        print(msg, file=sys.stderr)  # noqa: T201, bypasses the (possibly broken) file logger
    cost_parts = price_outcome(outcome, pins, plan.prices)
    plan.caps.add(outcome, cost_parts)
    if plan.store is not None:
        plan.store.record(
            plan.batch,
            outcome,
            trial.key,
            trial.index,
            judges=_read_judges(interview_dir),
            cost_eur=cost_parts.total(),
            judge_tokens=outcome.judge_tokens,
            cost_parts=cost_parts,
        )
    interview.log(f"DONE status={outcome.status} wall={outcome.wall_seconds}s")
    return outcome


async def _run_batch(
    trials: list[_Trial],
    client: AppClient,
    sim: SimUser,
    config: BenchConfig,
    plan: _Plan,
    pins: Pins,
    budget: Budget | None = None,
) -> list[Outcome]:
    """Chat kinds share `workers` slots, studies their own `study_workers`."""
    chat_slots = asyncio.Semaphore(plan.workers)
    study_slots = asyncio.Semaphore(plan.study_workers)

    async def _bounded(trial: _Trial) -> Outcome:
        slots = study_slots if trial.persona.kind == "study" else chat_slots
        async with slots:
            return await _run_one(trial, client, sim, config, plan, pins, budget)

    return list(await asyncio.gather(*(_bounded(trial) for trial in trials)))


def _load_config() -> BenchConfig | None:
    """The config, or None with a message already on stderr."""
    try:
        return BenchConfig()
    except ValidationError as exc:
        print(f"config error: {exc}", file=sys.stderr)  # noqa: T201, reported to the operator
        return None


def _pick_personas(args: argparse.Namespace) -> list[Persona] | None:
    """The chosen personas, or None with a message already on stderr."""
    only = args.only.split(",") if args.only else None
    kinds = args.kind.split(",") if args.kind else None
    tiers = args.tier.split(",") if args.tier else None
    try:
        return pick(load_personas(), n=args.n, only=only, kinds=kinds, tiers=tiers)
    except ValueError as exc:
        print(f"config error: {exc}", file=sys.stderr)  # noqa: T201, reported to the operator
        return None


def _flagged_config(config: BenchConfig, args: argparse.Namespace) -> BenchConfig:
    """The config with `--base-url` and `--assistant-model` applied."""
    update: dict[str, str] = {}
    if args.base_url and not args.launch:
        update["app_url"] = args.base_url
    if args.assistant_model:
        update["assistant_model"] = args.assistant_model
    return config.model_copy(update=update)


def _positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        msg = "must be at least 1"
        raise argparse.ArgumentTypeError(msg)
    return value


def _reuse_since(days: int | None) -> datetime | None:
    """The start of the reuse window, None when `--reuse` is off."""
    return None if days is None else datetime.now(UTC) - timedelta(days=days)


def _read_settings(config: BenchConfig) -> Settings:
    """The console store's settings as they are now."""
    triggers = TriggerStore(config.db_path)
    try:
        return triggers.settings(config.priced_models())
    finally:
        triggers.close()


def _read_prices(config: BenchConfig) -> dict[str, ModelPrice]:
    """The price table the console store holds, read once at batch start."""
    prices = _read_settings(config).prices
    return {model: rate for model, rate in prices.items() if rate is not None}


class ForeignCurrencyError(Exception):
    """The instance bills in a currency the eur columns and caps cannot hold."""


def _require_eur(currency: str | None) -> None:
    """Refuse the batch when the instance bills in anything but EUR, letting an older
    app without the field through."""
    if currency not in (None, "EUR"):
        msg = (
            f"instance bills in {currency}, the testbench's eur columns and "
            "caps need EUR"
        )
        raise ForeignCurrencyError(msg)


async def _drive(  # noqa: PLR0913, PLR0915 - the batch's fixed inputs and steps
    chosen: list[Persona],
    config: BenchConfig,
    plan: _Plan,
    client: AppClient | None,
    sim: SimUser | None,
    manifest: BatchManifest,
    *,
    launched: bool = False,
    app_commit: str | None = None,
    trials: int = 1,
    reuse_days: int | None = None,
) -> tuple[list[Outcome], Budget | None]:
    """Own an AppClient built from `config` unless one was injected for testing.

    Logs in once here, before any interview starts, as a fail-fast check of
    the credentials: the client logs in again on its own when the app's
    session expires.
    A launched instance has no assistant yet: its provider is configured
    here, from `TESTBENCH_ASSISTANT_*`, before the first turn. With a cap, the
    batch's run-cost ledger is built on the same client and handed back
    beside the outcomes. After login the pins are resolved once and written
    into `manifest`, which every trial's key and model check then read.
    """
    active_sim = sim or SimUser(sim_config(config))

    def _ledger(active: AppClient) -> Budget | None:
        if plan.cap_eur is None:
            return None
        return Budget(active, cap_eur=plan.cap_eur)

    async def _prepare(active: AppClient) -> None:
        await active.login()
        if launched:
            assistant = assistant_settings(config)
            if assistant is None:  # pragma: no cover - `_launch` refused earlier
                msg = "no assistant settings to configure the launched app with"
                raise RuntimeError(msg)
            await active.configure_assistant(
                assistant.base_url, assistant.api_key, assistant.models
            )
        if plan.review and not (plan.results_dir / _CAPABILITY).is_file():
            try:
                probe = await active.create_project(f"eval-{plan.batch}-capability")
                sheet = await build_capability_sheet(active, probe)
            except AppError as exc:
                print(f"capability sheet skipped: {exc}", file=sys.stderr)  # noqa: T201, operator-facing note
            else:
                (plan.results_dir / _CAPABILITY).write_text(sheet)

    async def _pin(active: AppClient) -> Pins:
        version = await active.version()
        settings = assistant_settings(config) if launched else None
        sim_cfg = sim_config(config)
        pins = resolve_pins(
            version=version,
            app_commit_flag=app_commit,
            checkout_sha=manifest.app.sha if manifest.app is not None else None,
            assistant_model_flag=config.assistant_model,
            settings_model=settings.models[0] if settings is not None else None,
            sim_model=sim_cfg.sim_model,
            judge_model=config.judge_model,
        )
        plan.watch.pinned = commit_from_version(version.get("version"))
        manifest.app_commit = pins.app_commit
        manifest.assistant_model = pins.assistant_model
        manifest.sim_model = pins.sim_model
        manifest.judge_model = pins.judge_model
        manifest.testbench_version = pins.testbench_version
        currency = version.get("currency")
        manifest.currency = currency if isinstance(currency, str) else None
        write_manifest(plan.results_dir, manifest)
        _require_eur(manifest.currency)
        return pins

    async def _run(active: AppClient) -> tuple[list[Outcome], Budget | None]:
        await _prepare(active)
        manifest.prices = _read_prices(config)
        pins = await _pin(active)
        budget = _ledger(active)
        store = BatchStore(config.db_path)
        store.start_batch(manifest)
        try:
            outcomes = await _run_batch(
                _trials(chosen, pins, trials),
                active,
                active_sim,
                config,
                replace(
                    plan,
                    store=store,
                    reuse_since=_reuse_since(reuse_days),
                    prices=manifest.prices,
                ),
                pins,
                budget,
            )
            manifest.commit_drift = plan.watch.drift
            store.finish_batch(plan.batch, datetime.now(UTC))
        finally:
            store.close()
        if budget is not None:
            await budget.refresh()
        return outcomes, budget

    if client is not None:
        return await _run(client)
    async with AppClient(config) as owned_client:
        return await _run(owned_client)


def _wait_for_interrupt(instance: AppInstance) -> None:
    """Block while the app serves, until Ctrl-C or the app exits."""
    with contextlib.suppress(KeyboardInterrupt):
        instance.process.wait()


# Module global so tests can swap the blocking wait out.
WAIT = _wait_for_interrupt


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        return sock.connect_ex(("127.0.0.1", port)) != 0


def _launch_console(
    config: BenchConfig, results_dir: Path, *, app_url: str, port: int
) -> ConsoleInstance | int:
    """Boot the console beside the batch's app (its span store the testbench
    data dir's), or an exit code with the reason on stderr."""
    console = ConsoleInstance.launch(
        sim_config(config),
        port=port or (config.port if _port_free(config.port) else free_port()),
        data_dir=config.data_dir,
        app_url=app_url,
        log_path=results_dir / _CONSOLE_LOG,
    )
    try:
        asyncio.run(console.wait_ready(config.app_boot_timeout))
    except (RuntimeError, TimeoutError) as exc:
        console.stop()
        return _error(str(exc))
    print(f"console: {console.base_url}", file=sys.stderr)  # noqa: T201, operator-facing pointer
    return console


@dataclass
class _Stack:
    """The batch's launched app and, beside it, its console."""

    app: AppInstance
    console: ConsoleInstance | None

    def stop(self) -> None:
        self.app.stop()
        if self.console is not None:
            self.console.stop()


def _launch_stack(
    config: BenchConfig,
    results_dir: Path,
    args: argparse.Namespace,
    *,
    data_dir: Path | None = None,
    preflight: bool = True,
) -> _Stack | int:
    """Boot the console (unless `--no-console`) and then the app with its
    spans pointed at it, or an exit code with the reason on stderr."""
    port = args.port or free_port()
    console: ConsoleInstance | None = None
    if args.console:
        started = _launch_console(
            config,
            results_dir,
            app_url=f"http://127.0.0.1:{port}",
            port=args.console_port,
        )
        if isinstance(started, int):
            return started
        console = started
    launched = _launch(
        config,
        results_dir,
        port,
        getattr(args, "run_concurrency", 1),
        otel_endpoint=console.base_url if console is not None else None,
        data_dir=data_dir,
        preflight=preflight,
    )
    if isinstance(launched, int):
        if console is not None:
            console.stop()
        return launched
    return _Stack(app=launched, console=console)


def _launch(
    config: BenchConfig,
    results_dir: Path,
    port: int,
    run_concurrency: int,
    *,
    otel_endpoint: str | None = None,
    data_dir: Path | None = None,
    preflight: bool = True,
) -> AppInstance | int:
    """Boot the batch's own app, or an exit code with the reason on stderr.

    `preflight` checks a fresh batch's needs first (assistant settings, a
    built frontend); a browse of an existing batch skips them.
    """
    if preflight and assistant_settings(config) is None:
        return _error(
            "--launch needs TESTBENCH_ASSISTANT_BASE_URL and "
            "TESTBENCH_ASSISTANT_MODELS (and usually TESTBENCH_ASSISTANT_API_KEY), "
            "or an assistant configured in "
            f"the app's own data dir ({config.assistant_from_data_dir})"
        )
    if preflight and not app_fingerprint(config.app_repo_path).static_built:
        return _error(
            f"no frontend bundle under {config.app_repo_path}; run "
            "`npx vite build` in frontend/app first"
        )
    instance = AppInstance.launch(
        config,
        data_dir=data_dir or results_dir / _APP_DIR,
        port=port,
        log_path=results_dir / _APP_LOG,
        run_concurrency=run_concurrency,
        otel_endpoint=otel_endpoint,
    )
    try:
        asyncio.run(instance.wait_ready(config.app_boot_timeout))
    except (RuntimeError, TimeoutError) as exc:
        instance.stop()
        return _error(str(exc))
    db_path = sqlite_path(instance.data_dir)
    if db_path.is_file():
        try:
            mode = set_wal(db_path)
        except Exception as exc:  # noqa: BLE001 - a tuning step, never fatal
            print(f"could not set WAL: {exc!r}", file=sys.stderr)  # noqa: T201, operator-facing note
        else:
            print(f"sqlite journal mode: {mode}", file=sys.stderr)  # noqa: T201, operator-facing note
    return instance


def _sweep_settings(
    args: argparse.Namespace,
    chosen: list[Persona],
    config: BenchConfig,
    seed_prefix: str,
) -> tuple[list[Persona], BenchConfig, float | None]:
    """The randomised sweep's knobs: the study templates drawn `--variants`
    times (a seeded draw's opener quoting its tile's sentence from the
    frontend registry), the sim temperature and the run cost cap, each
    from its flag, else the config."""
    seeds = tile_seeds(config.app_repo_path)
    drawn = [
        seed_opener(cand, seeds)
        for cand in _draw_variants(chosen, seed_prefix, args.variants)
    ]
    if args.sim_temperature is not None:
        config = config.model_copy(update={"sim_temperature": args.sim_temperature})
    cap_eur = args.budget_eur if args.budget_eur is not None else config.budget_eur
    return drawn, config, cap_eur


def _attach_cost(summary: Summary, budget: Budget | None, results_dir: Path) -> None:
    """The ledger's totals onto the summary, and `budget.json` beside it."""
    if budget is None:
        return
    spend = budget.spend()
    summary.cost = CostTotals(
        eur=spend.eur,
        cap_eur=spend.cap_eur,
        exhausted=budget.exhausted(),
    )
    budget.write(results_dir)


def _store_rows(config: BenchConfig, batch: str) -> list[TrialRow]:
    """The batch's rows from the store."""
    store = BatchStore(config.db_path)
    try:
        return store.rows(batch)
    finally:
        store.close()


def _gate_of(config: BenchConfig, rows: list[TrialRow]) -> GateResult:
    """The regression gate over `rows`, with the k and threshold set now."""
    settings = _read_settings(config)
    return regression_gate(rows, settings.k, settings.threshold)


def _cmd_run(  # noqa: PLR0911, PLR0915 - one flow from flags to the written report
    args: argparse.Namespace, client: AppClient | None, sim: SimUser | None
) -> int:
    config = _load_config()
    if config is None:
        return _CONFIG_ERROR
    chosen = _pick_personas(args)
    if chosen is None:
        return _CONFIG_ERROR
    if not chosen:
        return _error("no persona selected")

    batch = args.batch or datetime.now(UTC).strftime(_BATCH_FORMAT)
    seed_prefix = str(args.seed) if args.seed is not None else batch
    chosen, config, cap_eur = _sweep_settings(args, chosen, config, seed_prefix)
    # Absolute, since the app resolves relative paths against its repo.
    results_dir = ((args.results or config.results_dir) / batch).resolve()
    results_dir.mkdir(parents=True, exist_ok=True)

    stack: _Stack | None = None
    instance: AppInstance | None = None
    console: ConsoleInstance | None = None
    if args.launch:
        if client is not None:
            return _error("--launch cannot be combined with an injected client")
        started = _launch_stack(config, results_dir, args)
        if isinstance(started, int):
            return started
        stack, instance, console = started, started.app, started.console
        config = config.model_copy(
            update={
                "app_url": instance.base_url,
                "app_user": None,
                "app_email": None,
                "app_password": None,
            }
        )
    config = _flagged_config(config, args)

    plan = _Plan(
        batch=batch,
        seed_prefix=seed_prefix,
        until=args.until,
        project_id=args.project_id,
        results_dir=results_dir,
        workers=args.workers,
        study_workers=args.study_workers,
        review=args.review,
        variants=args.variants,
        cap_eur=cap_eur,
        caps=BatchCaps(args.token_cap, args.eur_cap),
    )
    assistant = assistant_settings(config) if instance is not None else None
    manifest = BatchManifest(
        batch=batch,
        started_at=now(),
        args={
            k: str(v) for k, v in vars(args).items() if k != "func" and v is not None
        },
        kinds=sorted({cand.kind for cand in chosen}),
        workers=plan.workers,
        study_workers=plan.study_workers,
        until=plan.until,
        token_cap=args.token_cap,
        eur_cap=args.eur_cap,
        aa=args.aa,
        launched=instance is not None,
        app_repo=str(config.app_repo_path) if instance is not None else None,
        app=app_fingerprint(config.app_repo_path) if instance is not None else None,
        app_data_dir=str(instance.data_dir) if instance is not None else None,
        assistant_base_url=assistant.base_url if assistant is not None else None,
        assistant_models=assistant.models if assistant is not None else [],
        sim_model=config.sim_model,
        port_at_run=instance.port if instance is not None else None,
        console_port_at_run=console.port if console is not None else None,
    )
    write_manifest(results_dir, manifest)

    try:
        outcomes, budget = asyncio.run(
            _drive(
                chosen,
                config,
                plan,
                client,
                sim,
                manifest,
                launched=instance is not None,
                app_commit=args.app_commit,
                trials=args.trials * (2 if args.aa else 1),
                reuse_days=(
                    (args.reuse_days or config.reuse_window_days)
                    if args.reuse
                    else None
                ),
            )
        )
    except ForeignCurrencyError as exc:
        return _error(str(exc))
    finally:
        if stack is not None and not args.keep_up:
            stack.stop()

    rows = _store_rows(config, batch)
    gate = _gate_of(config, rows)
    summary = summarize(batch, outcomes, _read_reviews(results_dir), rows)
    _attach_cost(summary, budget, results_dir)
    spend = plan.caps.spent()
    summary.caps = CapsSummary(
        token_cap=plan.caps.token_cap,
        eur_cap=plan.caps.eur_cap,
        tokens=spend.tokens,
        eur=spend.eur,
    )
    write_summary(results_dir, summary)
    manifest.finished_at = now()
    write_manifest(results_dir, manifest)
    (results_dir / "digest.md").write_text(build_digest(manifest, rows, gate))
    index = write_index(results_dir, summary, manifest, config.app_url)
    print(summary.model_dump_json(indent=2))  # noqa: T201, the batch's own report to the operator
    print(f"index: {index}", file=sys.stderr)  # noqa: T201, operator-facing pointer

    if stack is not None and args.keep_up:
        print(  # noqa: T201, operator-facing pointer
            f"app still serving at {config.app_url} (Ctrl-C to stop)", file=sys.stderr
        )
        try:
            WAIT(stack.app)
        finally:
            stack.stop()

    return int(gate.failed)


def _cmd_browse(
    args: argparse.Namespace, _client: AppClient | None, _sim: SimUser | None
) -> int:
    config = _load_config()
    if config is None:
        return _CONFIG_ERROR
    results_dir = ((args.results or config.results_dir) / args.batch).resolve()
    if not (results_dir / "manifest.json").is_file():
        return _error(
            f"no manifest under {results_dir}; was the batch run with --launch?"
        )
    manifest = read_manifest(results_dir)
    data_dir = results_dir / _APP_DIR
    if not data_dir.is_dir():
        return _error(f"no app data dir under {results_dir}")

    started = _launch_stack(
        config,
        results_dir,
        args,
        data_dir=data_dir,
        preflight=False,
    )
    if isinstance(started, int):
        return started
    stack, instance = started, started.app

    summary_path = results_dir / "summary.json"
    index: Path | None = None
    if summary_path.is_file():
        summary = Summary.model_validate(json.loads(summary_path.read_text()))
        index = write_index(results_dir, summary, manifest, instance.base_url)
    print(f"app: {instance.base_url}", file=sys.stderr)  # noqa: T201, operator-facing pointer
    if index is not None:
        print(f"index: {index}", file=sys.stderr)  # noqa: T201, operator-facing pointer
        if args.open:
            webbrowser.open(index.as_uri())
    try:
        WAIT(instance)
    finally:
        stack.stop()
    return 0


def _add_console_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--console",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "also run the testbench console beside the app, with the app's turn "
            "spans pointed at it (its span store is the testbench data dir's)"
        ),
    )
    parser.add_argument(
        "--console-port",
        type=int,
        default=0,
        help="the console's port (default: TESTBENCH_PORT when free, else a free one)",
    )


async def _review_batch(
    config: BenchConfig,
    batch_dir: Path,
    only: list[str] | None,
    *,
    force: bool,
    base_url: str | None,
) -> list[Review | None]:
    judge = Judge(sim_config(config))
    capability = _read_capability(batch_dir)
    outcomes = read_outcomes(batch_dir)
    if only:
        outcomes = [o for o in outcomes if o.name in only or o.key in only]
    client = (
        AppClient(config.model_copy(update={"app_url": base_url})) if base_url else None
    )
    reviews: list[Review | None] = []
    try:
        if client is not None:
            await client.login()
        for outcome in outcomes:
            interview_dir = batch_dir / outcome.name
            if (interview_dir / "review.json").is_file() and not force:
                print(  # noqa: T201, operator-facing note
                    f"{outcome.name}: already reviewed", file=sys.stderr
                )
                continue
            if outcome.status == "infra":
                print(  # noqa: T201, operator-facing note
                    f"{outcome.name}: the app failed, nothing to judge",
                    file=sys.stderr,
                )
                continue
            log = _make_logger(outcome.name, interview_dir / "driver.log")
            review = await _review_one(
                judge, interview_dir, capability, client=client, log=log
            )
            reviews.append(review)
            if review is not None:
                log(f"reviewed: goal {'met' if review.goal_met else 'missed'}")
    finally:
        if client is not None:
            await client.__aexit__(None, None, None)
    return reviews


def _cmd_review(
    args: argparse.Namespace, _client: AppClient | None, _sim: SimUser | None
) -> int:
    config = _load_config()
    if config is None:
        return _CONFIG_ERROR
    if args.judge_model:
        config = config.model_copy(update={"judge_model": args.judge_model})
    batch_dir = ((args.results or config.results_dir) / args.batch).resolve()
    if not batch_dir.is_dir():
        return _error(f"no batch under {batch_dir}")
    only = args.only.split(",") if args.only else None
    asyncio.run(
        _review_batch(config, batch_dir, only, force=args.force, base_url=args.base_url)
    )
    outcomes = read_outcomes(batch_dir)
    rows = _store_rows(config, args.batch)
    summary = summarize(args.batch, outcomes, _read_reviews(batch_dir), rows)
    write_summary(batch_dir, summary)
    manifest = (
        read_manifest(batch_dir) if (batch_dir / "manifest.json").is_file() else None
    )
    if manifest is not None:
        gate = _gate_of(config, rows)
        (batch_dir / "digest.md").write_text(build_digest(manifest, rows, gate))
    base_url = args.base_url or (
        f"http://127.0.0.1:{manifest.port_at_run}"
        if manifest and manifest.port_at_run
        else config.app_url
    )
    write_index(batch_dir, summary, manifest, base_url)
    for row in summary.rows:
        verdict = "not reviewed" if row.score is None else f"{row.score:.1f}/5"
        goal = (
            ""
            if row.goal_met is None
            else (" goal met" if row.goal_met else " goal missed")
        )
        print(f"{row.name}\t{row.status}\t{verdict}{goal}")  # noqa: T201, the command's own report
    return 0


def _add_reuse_flags(run: argparse.ArgumentParser) -> None:
    run.add_argument(
        "--reuse",
        action="store_true",
        help="skip a trial already recorded under the same key within the window",
    )
    run.add_argument(
        "--reuse-days",
        type=_positive_int,
        default=None,
        help="the reuse window in days (default: TESTBENCH_REUSE_WINDOW_DAYS, 7)",
    )


def _add_batch_flags(run: argparse.ArgumentParser) -> None:
    run.add_argument(
        "--aa",
        action="store_true",
        help="A/A run: twice --trials, odd trial indexes as half A and even as "
        "half B; the digest reports the halves' difference as the noise floor",
    )
    run.add_argument(
        "--token-cap",
        type=_positive_int,
        default=None,
        help="per-batch cap on assistant, sim and judge tokens (input plus output) "
        "of finished interviews; unlike TESTBENCH_TOKEN_CAP, which bounds one "
        "interview. Once crossed, no new interview starts",
    )
    run.add_argument(
        "--eur-cap",
        type=float,
        default=None,
        help="per-batch cap on the finished interviews' cost_eur; unlike "
        "--budget-eur, which caps the runs' cost. Once crossed, no new interview "
        "starts",
    )
    run.add_argument(
        "--tier",
        default=None,
        help="comma-separated tiers (regression, capability)",
    )
    run.add_argument(
        "--budget-eur",
        type=float,
        default=None,
        help="cap on the runs' cost as the app's ledger charged it "
        "(overrides TESTBENCH_BUDGET_EUR); runs are cancelled once it is reached",
    )


def add_subcommands(parser: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    """Register the `evals` group (`list`, `run`, `browse`) on the umbrella CLI."""
    evals = parser.add_parser("evals", help="headless eval harness")
    subparsers = evals.add_subparsers(dest="evals_command", required=True)

    list_parser = subparsers.add_parser("list", help="list every packaged persona")
    list_parser.add_argument(
        "--kind", default=None, help=f"comma-separated kinds ({', '.join(KINDS)})"
    )
    list_parser.add_argument(
        "--variants",
        type=int,
        default=0,
        help="also print N draws of every study template (dry, nothing runs)",
    )
    list_parser.add_argument(
        "--seed", default=None, help="the draws' seed prefix (default: 'list')"
    )
    list_parser.set_defaults(func=_cmd_list)

    run = subparsers.add_parser("run", help="drive a batch of simulated interviews")
    run.add_argument(
        "--n",
        type=int,
        default=None,
        help="cap on interviews (default: every selected persona)",
    )
    run.add_argument(
        "--kind", default=None, help=f"comma-separated kinds ({', '.join(KINDS)})"
    )
    run.add_argument(
        "--only", default=None, help="comma-separated persona keys, names or topics"
    )
    run.add_argument("--until", choices=["bundle", "results"], default="bundle")
    run.add_argument(
        "--workers",
        type=int,
        default=4,
        help="concurrent concept/app/network interviews",
    )
    run.add_argument(
        "--study-workers", type=int, default=1, help="concurrent study interviews"
    )
    run.add_argument("--project-id", type=UUID, default=None)
    run.add_argument(
        "--seed", default=None, help="overrides the batch id in the per-interview seed"
    )
    run.add_argument(
        "--variants",
        type=int,
        default=1,
        help="draws per study persona template (each draw is its own interview)",
    )
    run.add_argument(
        "--trials",
        type=_positive_int,
        default=1,
        help="runs per persona (each its own trial, named <name>-t<i> when above 1)",
    )
    _add_reuse_flags(run)
    run.add_argument(
        "--app-commit",
        default=None,
        help="the app commit to pin (default: the checkout's, else the version "
        "endpoint's)",
    )
    run.add_argument(
        "--assistant-model",
        default=None,
        help="the assistant model sessions ask for and the manifest pins "
        "(default: the app's first model)",
    )
    _add_batch_flags(run)
    run.add_argument(
        "--sim-temperature",
        type=float,
        default=None,
        help="the sim user's sampling temperature, overrides TESTBENCH_SIM_TEMPERATURE",
    )
    run.add_argument(
        # %% escapes argparse's own %-substitution in help text
        "--batch",
        default=None,
        help=f"batch id (default: {_BATCH_FORMAT.replace('%', '%%')})",
    )
    run.add_argument(
        "--results", type=Path, default=None, help="overrides TESTBENCH_RESULTS_DIR"
    )
    target = run.add_mutually_exclusive_group()
    target.add_argument(
        "--launch",
        action="store_true",
        help="boot a fresh local-mode app on results/<batch>/app for this batch",
    )
    target.add_argument(
        "--base-url",
        default=None,
        help="drive this running app instead of TESTBENCH_APP_URL",
    )
    run.add_argument(
        "--port",
        type=int,
        default=0,
        help="with --launch: the port (default: a free one)",
    )
    run.add_argument(
        "--run-concurrency",
        type=int,
        default=1,
        help="with --launch: the app's RUN_CONCURRENCY",
    )
    run.add_argument(
        "--keep-up",
        action="store_true",
        help="with --launch: keep the app serving after the batch, until Ctrl-C",
    )
    run.add_argument(
        "--review",
        action="store_true",
        help="judge each interview as it finishes and post the review into the app",
    )
    _add_console_flags(run)
    run.set_defaults(func=_cmd_run)

    review = subparsers.add_parser(
        "review", help="judge a finished batch's interviews from their evidence"
    )
    review.add_argument("batch")
    review.add_argument(
        "--only", default=None, help="comma-separated interview names or keys"
    )
    review.add_argument(
        "--judge-model", default=None, help="overrides TESTBENCH_JUDGE_MODEL"
    )
    review.add_argument(
        "--force", action="store_true", help="re-judge reviewed interviews"
    )
    review.add_argument(
        "--base-url",
        default=None,
        help="post each review as a report into this running app",
    )
    review.add_argument(
        "--results", type=Path, default=None, help="overrides TESTBENCH_RESULTS_DIR"
    )
    review.set_defaults(func=_cmd_review)

    from testbench.evals.retrieval.cli import add_parser  # noqa: PLC0415 - import cycle

    add_parser(subparsers)
    _add_browse(subparsers)


def _add_browse(subparsers: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    browse = subparsers.add_parser(
        "browse", help="boot the app on a finished batch's data dir"
    )
    browse.add_argument("batch")
    browse.add_argument("--port", type=int, default=0, help="default: a free port")
    browse.add_argument(
        "--open", action="store_true", help="open the batch index in a browser"
    )
    browse.add_argument(
        "--results", type=Path, default=None, help="overrides TESTBENCH_RESULTS_DIR"
    )
    _add_console_flags(browse)
    browse.set_defaults(func=_cmd_browse)


def run_evals(
    args: argparse.Namespace, *, client: AppClient | None, sim: SimUser | None
) -> int:
    """Dispatch to the subcommand's own handler, set on `args.func` at parse time."""
    result: int = args.func(args, client, sim)
    return result
