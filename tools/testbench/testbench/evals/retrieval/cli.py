"""`testbench evals retrieval`: gold cases run single-turn against the app."""

from __future__ import annotations

import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

from testbench.batches import BatchStore
from testbench.client import AppClient
from testbench.evals import cli as main_cli
from testbench.evals.digest import build as build_digest
from testbench.evals.instance import app_fingerprint
from testbench.evals.outcome import Outcome, summarize, write_summary
from testbench.evals.pins import Pins, resolve_pins, retrieval_trial_key
from testbench.evals.report import BatchManifest, now, write_index, write_manifest
from testbench.evals.retrieval.compare import build_comparison
from testbench.evals.retrieval.gold import GoldCase, GoldError, GoldSet, load_gold
from testbench.evals.retrieval.judge import AnswerJudge
from testbench.evals.retrieval.run import retrieval_trial_name, run_case

if TYPE_CHECKING:
    import argparse

    from testbench.config import BenchConfig

_TIERS = ("regression", "capability", "all")


def new_judge(config: BenchConfig) -> AnswerJudge:
    """The answer judge on the sim endpoint; tests swap this for a stub."""
    return AnswerJudge(main_cli._sim_config(config))  # noqa: SLF001


def _select(gold: GoldSet, args: argparse.Namespace) -> list[GoldCase]:
    only = set(args.only.split(",")) if args.only else None
    kinds = set(args.case_kind.split(",")) if args.case_kind else None
    return [
        case
        for case in gold.cases
        if args.tier in ("all", case.tier)
        and (only is None or case.id in only)
        and (kinds is None or case.kind in kinds)
    ]


def _load_cases(
    app_repo: Path, args: argparse.Namespace
) -> tuple[GoldSet, list[GoldCase]] | int:
    """The gold set and the selected cases, or an exit code with the reason
    on stderr."""
    try:
        gold = load_gold(app_repo, args.model, args.gold_root)
    except GoldError as exc:
        return main_cli._error(f"the gold set is invalid:\n{exc}")  # noqa: SLF001
    cases = _select(gold, args)
    if not cases:
        return main_cli._error(  # noqa: SLF001
            "no case selected; pass --tier capability or --tier all"
        )
    return gold, cases


async def _drive(  # noqa: PLR0913 - the batch's fixed inputs
    cases: list[GoldCase],
    gold: GoldSet,
    config: BenchConfig,
    args: argparse.Namespace,
    client: AppClient | None,
    manifest: BatchManifest,
    results_dir: Path,
    *,
    launched: bool,
) -> list[Outcome] | int:
    """Log in, pin, run every trial behind a semaphore and record each one.
    An exit code instead of outcomes when the pins are unusable."""
    judge = None if args.no_judge else new_judge(config)

    async def _run(active: AppClient) -> list[Outcome] | int:
        await active.login()
        settings = main_cli._assistant_settings(config) if launched else None  # noqa: SLF001
        if settings is not None:
            await active.configure_assistant(
                settings.base_url, settings.api_key, settings.models
            )
        pins: Pins = resolve_pins(
            version=await active.version(),
            app_commit_flag=args.app_commit,
            checkout_sha=manifest.app.sha if manifest.app is not None else None,
            assistant_model_flag=config.assistant_model,
            settings_model=settings.models[0] if settings is not None else None,
            sim_model="none",
            judge_model=judge.model_name if judge is not None else None,
        )
        if judge is not None and pins.judge_model == pins.assistant_model:
            return main_cli._error(  # noqa: SLF001
                "the judge must run on a different model than the answerer"
            )
        manifest.app_commit = pins.app_commit
        manifest.assistant_model = pins.assistant_model
        manifest.sim_model = pins.sim_model
        manifest.judge_model = pins.judge_model
        manifest.testbench_version = pins.testbench_version
        write_manifest(results_dir, manifest)
        project_id = args.project_id
        if project_id is None:
            project_id = await active.create_project(f"eval-{args.batch}-retrieval")
            await active.ensure_workflow(project_id)
        store = BatchStore(config.db_path)
        store.start_batch(manifest)
        gate = asyncio.Semaphore(args.workers)

        async def _trial(case: GoldCase, index: int) -> Outcome:
            suffix = f"-t{index}" if args.trials > 1 else ""
            name = retrieval_trial_name(args.batch, case.id, suffix)
            async with gate:
                outcome = await run_case(
                    active,
                    project_id,
                    case,
                    gold,
                    judge,
                    results_dir / name,
                    model=config.assistant_model,
                )
            key = retrieval_trial_key(case, pins, index)
            outcome.trial_key = key
            outcome.trial_index = index
            verdict = outcome.retrieval.answer if outcome.retrieval else None
            store.record(
                args.batch,
                outcome,
                key,
                index,
                judges={"answer": verdict.model_dump()} if verdict else {},
            )
            return outcome

        try:
            outcomes = await asyncio.gather(
                *(_trial(case, i) for case in cases for i in range(args.trials))
            )
            store.finish_batch(args.batch, datetime.now(UTC))
        finally:
            store.close()
        return list(outcomes)

    if client is not None:
        return await _run(client)
    async with AppClient(config) as owned:
        return await _run(owned)


def cmd_retrieval(
    args: argparse.Namespace, client: AppClient | None, sim: object
) -> int:
    del sim
    config = main_cli._load_config()  # noqa: SLF001
    if config is None:
        return main_cli._CONFIG_ERROR  # noqa: SLF001
    app_repo = config.app_repo_path
    picked = _load_cases(app_repo, args)
    if isinstance(picked, int):
        return picked
    gold, cases = picked

    args.batch = args.batch or datetime.now(UTC).strftime(main_cli._BATCH_FORMAT)  # noqa: SLF001
    results_dir = ((args.results or config.results_dir) / args.batch).resolve()
    results_dir.mkdir(parents=True, exist_ok=True)

    stack: main_cli._Stack | None = None
    if args.launch:
        if client is not None:
            return main_cli._error(  # noqa: SLF001
                "--launch cannot be combined with an injected client"
            )
        started = main_cli._launch_stack(config, results_dir, args)  # noqa: SLF001
        if isinstance(started, int):
            return started
        stack = started
        config = config.model_copy(
            update={
                "app_url": started.app.base_url,
                "app_user": None,
                "app_email": None,
                "app_password": None,
            }
        )
    config = main_cli._flagged_config(config, args)  # noqa: SLF001
    if args.judge_model:
        config = config.model_copy(update={"judge_model": args.judge_model})

    assistant = main_cli._assistant_settings(config) if stack else None  # noqa: SLF001
    manifest = BatchManifest(
        batch=args.batch,
        started_at=now(),
        args={
            k: str(v) for k, v in vars(args).items() if k != "func" and v is not None
        },
        kinds=sorted({case.kind for case in cases}),
        workers=args.workers,
        launched=stack is not None,
        app_repo=str(app_repo) if stack is not None else None,
        app=app_fingerprint(app_repo) if stack is not None else None,
        app_data_dir=str(stack.app.data_dir) if stack is not None else None,
        assistant_base_url=assistant.base_url if assistant is not None else None,
        assistant_models=assistant.models if assistant is not None else [],
        port_at_run=stack.app.port if stack is not None else None,
        console_port_at_run=(
            stack.console.port if stack is not None and stack.console else None
        ),
        gold_digest=gold.digest,
        gold_model=gold.model,
    )
    write_manifest(results_dir, manifest)

    try:
        outcomes = asyncio.run(
            _drive(
                cases,
                gold,
                config,
                args,
                client,
                manifest,
                results_dir,
                launched=stack is not None,
            )
        )
    finally:
        if stack is not None and not args.keep_up:
            stack.stop()
    if isinstance(outcomes, int):
        return outcomes

    rows = main_cli._store_rows(config, args.batch)  # noqa: SLF001
    summary = summarize(args.batch, outcomes, None, rows)
    write_summary(results_dir, summary)
    manifest.finished_at = now()
    write_manifest(results_dir, manifest)
    (results_dir / "digest.md").write_text(build_digest(manifest, rows))
    index = write_index(results_dir, summary, manifest, config.app_url)
    print(json.dumps(summary.model_dump(mode="json"), indent=2))  # noqa: T201, the batch's own report
    print(f"index: {index}", file=sys.stderr)  # noqa: T201, operator-facing pointer

    if stack is not None and args.keep_up:
        print(  # noqa: T201, operator-facing pointer
            f"app still serving at {config.app_url} (Ctrl-C to stop)", file=sys.stderr
        )
        try:
            main_cli.WAIT(stack.app)
        finally:
            stack.stop()
    return main_cli._gate(rows)  # noqa: SLF001


def cmd_compare(args: argparse.Namespace, client: AppClient | None, sim: object) -> int:
    """Print the comparison of two batches and write it beside the candidate."""
    del client, sim
    config = main_cli._load_config()  # noqa: SLF001
    if config is None:
        return main_cli._CONFIG_ERROR  # noqa: SLF001
    store = BatchStore(config.db_path)
    try:
        loaded = {}
        for name in (args.baseline, args.candidate, args.aa):
            if name is None:
                continue
            manifest = store.manifest(name)
            if manifest is None:
                print(f"unknown batch: {name}", file=sys.stderr)  # noqa: T201, reported to the operator
                return 1
            loaded[name] = (manifest, store.rows(name))
    finally:
        store.close()
    aa = loaded[args.aa] if args.aa else None
    text = build_comparison(loaded[args.baseline], loaded[args.candidate], aa)
    print(text, end="")  # noqa: T201, the report is the output
    out = (args.results or config.results_dir) / args.candidate
    out.mkdir(parents=True, exist_ok=True)
    (out / f"compare-{args.baseline}.md").write_text(text)
    return 0


def add_parser(subparsers: argparse._SubParsersAction) -> None:  # type: ignore[type-arg]
    """Register `evals retrieval`."""
    run = subparsers.add_parser(
        "retrieval", help="run the gold retrieval cases and score card opens"
    )
    run.add_argument("--model", default="pypsa-eur", help="the gold set's model")
    run.add_argument("--tier", choices=_TIERS, default="regression")
    run.add_argument("--case-kind", default=None, help="comma-separated case kinds")
    run.add_argument("--only", default=None, help="comma-separated case ids")
    run.add_argument("--trials", type=main_cli._positive_int, default=1)  # noqa: SLF001
    run.add_argument("--workers", type=int, default=4)
    run.add_argument("--project-id", type=UUID, default=None)
    run.add_argument("--assistant-model", default=None)
    run.add_argument("--judge-model", default=None)
    run.add_argument("--no-judge", action="store_true")
    run.add_argument("--app-commit", default=None)
    run.add_argument("--batch", default=None)
    run.add_argument("--results", type=Path, default=None)
    run.add_argument("--gold-root", type=Path, default=None)
    target = run.add_mutually_exclusive_group()
    target.add_argument("--launch", action="store_true")
    target.add_argument("--base-url", default=None)
    run.add_argument("--port", type=int, default=0)
    run.add_argument("--keep-up", action="store_true")
    main_cli._add_console_flags(run)  # noqa: SLF001
    run.set_defaults(func=cmd_retrieval)
    compare = subparsers.add_parser(
        "compare", help="set two retrieval batches side by side against the A/A floor"
    )
    compare.add_argument("baseline")
    compare.add_argument("candidate")
    compare.add_argument(
        "--aa", default=None, help="a batch of repeats of the baseline"
    )
    compare.add_argument("--results", type=Path, default=None)
    compare.set_defaults(func=cmd_compare)
