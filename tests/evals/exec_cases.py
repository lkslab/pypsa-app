"""Cases for the exec composition evals: data, truths and the grader.

Each case asks for one number, bus or path set that `statistics`,
`query_network` or `list_workflow_configs` would answer, so the eval can
withhold those tools and check the model composes the pandas/SQL equivalent
through `run_python`. Pure data and helpers: no fixtures, so the default suite
(`tests/test_eval_exec_cases.py`) runs every `reference_script` against its
`truth` without a model.

There is no name-clash case: `ac_dc_meshed` names its loads after its buses,
but pypsa renames those on import ("London" -> "London-Load"), so the record
carries no clash.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Literal

import pypsa

from pypsa_app.backend.kernel.record import write_network_record
from pypsa_app.backend.services.agent.workflow_configs import list_workflow_configs
from tests.helpers.networks import example_network, solved

RECORD_PATH = "networks/ac_dc_meshed.record"
WEIGHTING = 2.0
ANSWER_SUFFIX = " Finish with one line `ANSWER: <value>`."
_PATHS_SUFFIX = " Finish with one line `ANSWER: <value>` (paths comma-separated)."

Truth = float | str | frozenset[str]

# (relative path, content) of the config tree and its distractors.
_CONFIG_FILES = {
    "config/config.default.yaml": "run: {name: default}\n",
    "config/test/config.validator.yaml": "run: {name: validator}\n",
    "config.custom.yaml": "run: {name: custom}\n",
    "envs/environment.yaml": "name: env\n",
    "config/.hidden/x.yaml": "x: 1\n",
    ".snakemake/log.yaml": "log: 1\n",
}


@dataclass(frozen=True)
class ExecCase:
    id: str
    family: Literal["statistics", "query_network", "list_workflow_configs"]
    prompt: str
    truth: Callable[[pypsa.Network, Path], Truth]
    # Prints the `ANSWER:` line from the project dir, as `run_python` would run it.
    reference_script: str


@cache
def exec_network() -> pypsa.Network:
    """The solved `ac_dc_meshed` the cases' truths are computed from.

    Snapshot weightings are scaled after the solve so an unweighted energy sum
    differs from the weighted one; truth and the model read the same record.
    """
    n = solved(example_network("ac_dc_meshed"))
    n.snapshot_weightings = n.snapshot_weightings * WEIGHTING
    return n


def seed_exec_project(workdir: Path) -> None:
    """The solved record plus the workflow config tree, written into `workdir`."""
    record = workdir / RECORD_PATH
    record.parent.mkdir(parents=True, exist_ok=True)
    write_network_record(exec_network(), record)
    for rel, content in _CONFIG_FILES.items():
        path = workdir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)


_OPEN = f'import pypsa\nn = pypsa.Network("{RECORD_PATH}")\n'

EXEC_CASES: tuple[ExecCase, ...] = (
    ExecCase(
        id="wind-optimal-capacity",
        family="statistics",
        prompt=(
            "What is the total optimal wind generator capacity in MW in the "
            f"ac_dc_meshed network?{ANSWER_SUFFIX}"
        ),
        truth=lambda n, _w: float(
            n.statistics.optimal_capacity(
                components="Generator", groupby="carrier"
            ).loc["wind"]
        ),
        reference_script=_OPEN
        + "g = n.generators\n"
        + 'print("ANSWER:", g.loc[g.carrier == "wind", "p_nom_opt"].sum())\n',
    ),
    ExecCase(
        id="gas-supply",
        family="statistics",
        prompt=(
            "How much energy in MWh do the gas generators supply over the whole "
            "horizon of the ac_dc_meshed network, snapshot weightings applied?"
            f"{ANSWER_SUFFIX}"
        ),
        truth=lambda n, _w: float(
            n.statistics.supply(components="Generator", groupby="carrier").loc["gas"]
        ),
        reference_script=_OPEN
        + "gas = n.generators.index[n.generators.carrier == 'gas']\n"
        + "w = n.snapshot_weightings.generators\n"
        + 'print("ANSWER:", n.generators_t.p[gas].mul(w, axis=0).sum().sum())\n',
    ),
    ExecCase(
        id="system-cost",
        family="statistics",
        prompt=(
            "What is the total system cost (capex plus opex, in currency units) "
            f"of the solved ac_dc_meshed network?{ANSWER_SUFFIX}"
        ),
        truth=lambda n, _w: float(n.statistics.system_cost().sum()),
        reference_script=_OPEN
        + 'print("ANSWER:", n.statistics.capex().sum() + n.statistics.opex().sum())\n',
    ),
    ExecCase(
        id="generator-bus",
        family="query_network",
        prompt=(
            f"Which bus is the generator 'Norway Wind' attached to?{ANSWER_SUFFIX}"
        ),
        truth=lambda n, _w: str(n.generators.at["Norway Wind", "bus"]),
        reference_script=_OPEN
        + 'print("ANSWER:", n.generators.at["Norway Wind", "bus"])\n',
    ),
    ExecCase(
        id="line-count",
        family="query_network",
        prompt=f"How many AC lines does the ac_dc_meshed network have?{ANSWER_SUFFIX}",
        truth=lambda n, _w: float(len(n.lines)),
        reference_script=_OPEN + 'print("ANSWER:", len(n.lines))\n',
    ),
    ExecCase(
        id="peak-load",
        family="query_network",
        prompt=(
            "What is the peak total load in MW (the maximum over snapshots of "
            f"the summed load) in the ac_dc_meshed network?{ANSWER_SUFFIX}"
        ),
        truth=lambda n, _w: float(n.loads_t.p_set.sum(axis=1).max()),
        reference_script=_OPEN
        + 'print("ANSWER:", n.loads_t.p_set.sum(axis=1).max())\n',
    ),
    ExecCase(
        id="workflow-configs",
        family="list_workflow_configs",
        prompt=(
            "List every workflow config file in this project: each YAML under "
            "config/ (recursively) and each root-level config*.yaml, skipping "
            f"hidden directories.{_PATHS_SUFFIX}"
        ),
        truth=lambda _n, workdir: frozenset(list_workflow_configs(workdir)),
        reference_script=(
            "from pathlib import Path\n"
            "found = {p.as_posix() for p in Path('config').rglob('*.yaml')\n"
            "         if not any(s.startswith('.') for s in p.parts)}\n"
            "found |= {p.as_posix() for p in Path('.').glob('config*.yaml')}\n"
            'print("ANSWER:", ", ".join(sorted(found)))\n'
        ),
    ),
)

_ANSWER_LINE = re.compile(r"^\W*ANSWER:\s*(.+?)\s*$", re.MULTILINE)
_NUMBER = re.compile(r"[-+]?\d[\d,]*\.?\d*(?:[eE][-+]?\d+)?")


def _last_answer(text: str) -> str | None:
    found = _ANSWER_LINE.findall(text)
    return found[-1].strip("`*_ ") if found else None


def grade(case: ExecCase, answer_text: str, truth: Truth) -> bool:
    """Whether the last `ANSWER:` line matches `truth`.

    A number passes within 1% relative, a string matches case-insensitively, a
    set of paths must match exactly.
    """
    answer = _last_answer(answer_text)
    if answer is None:
        return False
    if isinstance(truth, frozenset):
        return (
            frozenset(p.strip("`'\" ") for p in answer.split(",") if p.strip()) == truth
        )
    if isinstance(truth, str):
        return answer.strip("`'\" ").casefold() == truth.casefold()
    match = _NUMBER.search(answer)
    if match is None:
        return False
    return abs(float(match.group().replace(",", "")) - truth) <= 0.01 * abs(truth)
