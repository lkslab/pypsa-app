"""Replay the figure ranker over labelled conversations and report its timing.

    uv run python scripts/figure_replay.py tests/evals/figures/labels/*.yaml
    uv run python scripts/figure_replay.py --fit labels/*.yaml

The provider comes from the environment: `EVAL_DECISION_URL`, `EVAL_DECISION_KEY`
and `EVAL_DECISION_MODEL` name a Jev endpoint; without them the replay runs on
the prior alone (`--provider prior`), which is what the gate does at a seed or
an event when no provider answers. Labels format: `services/agent/figures/
replay.py::load_spec`. lkslab/pypsa-app#495, step B9.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from pypsa_app.backend.schemas.turn import ModelConfig
from pypsa_app.backend.services.agent.figures.provider import Decider, jev_decider
from pypsa_app.backend.services.agent.figures.replay import fit, load_spec, replay


def _decider(choice: str) -> tuple[Decider | None, str]:
    if choice == "prior":
        return None, "prior"
    url, key, model = (
        os.environ.get("EVAL_DECISION_URL"),
        os.environ.get("EVAL_DECISION_KEY"),
        os.environ.get("EVAL_DECISION_MODEL"),
    )
    if not (url and model):
        if choice == "jev":
            sys.exit("--provider jev needs EVAL_DECISION_URL and EVAL_DECISION_MODEL")
        return None, "prior"
    config = ModelConfig(model=model, api_key=key, base_url=url, kind="decision")
    return jev_decider(config), "jev"


async def _main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("labels", nargs="+", type=Path)
    parser.add_argument("--provider", choices=("auto", "jev", "prior"), default="auto")
    parser.add_argument(
        "--fit", action="store_true", help="grid-search the gate constants"
    )
    parser.add_argument(
        "--json", action="store_true", help="print JSON instead of a table"
    )
    args = parser.parse_args()
    decider, provider = _decider(args.provider)
    specs = [load_spec(path) for path in args.labels]
    if args.fit:
        ranked = await fit(specs, decider)
        rows = [{"constants": c, **m} for c, m in ranked[:10]]
        sys.stdout.write(
            (json.dumps(rows, indent=2) if args.json else _table(rows)) + "\n"
        )
        return 0
    report = []
    for spec in specs:
        run = await replay(spec, decider)
        report.append(
            {
                "conversation": spec.name,
                "provider": provider,
                "turns": spec.turns,
                "provider_failures": run.provider_failures,
                **{k: round(v, 3) for k, v in run.metrics.items()},
            }
        )
    sys.stdout.write(
        (json.dumps(report, indent=2) if args.json else _table(report)) + "\n"
    )
    return 0


def _table(rows: list[dict[str, Any]]) -> str:
    if not rows:
        return "nothing to report"
    keys = list(rows[0])
    widths = {k: max(len(k), *(len(str(r.get(k, ""))) for r in rows)) for k in keys}
    head = "  ".join(k.ljust(widths[k]) for k in keys)
    body = ["  ".join(str(r.get(k, "")).ljust(widths[k]) for k in keys) for r in rows]
    return "\n".join([head, *body])


if __name__ == "__main__":
    sys.exit(asyncio.run(_main()))
