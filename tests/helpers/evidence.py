"""Shared failure-evidence fixtures for the plugin and hub seams.

`job_error_event` builds the wire dict the logger plugin emits on a failed
job, so the hub tests feed `apply_events` exactly what the plugin writes.
"""

from __future__ import annotations

import stat
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Sequence
    from pathlib import Path

# A Snakemake per-job DAG-build failure: the log ends in a frameless
# `WorkflowError:` block with the message on the next line and no traceback.
SCHEDULER_LOG_ZENODO_504 = """\
Building DAG of jobs...
Using shell: /usr/bin/bash
Provided cores: 4
Rules claiming more threads will be scaled down.
Select jobs to execute...
WorkflowError:
Failed to open source file https://zenodo.org/records/10115127/files/natura.tiff
HTTPError: 504 Server Error: Gateway Time-out for url: https://zenodo.org/records/10115127/files/natura.tiff
"""

ZENODO_CAUSE = (
    "WorkflowError: Failed to open source file "
    "https://zenodo.org/records/10115127/files/natura.tiff"
)

RULE_LOG_SOLVER_INFEASIBLE = """\
INFO:linopy.model: Solve problem using Highs solver
Running HiGHS 1.7.2: Copyright (c) 2024 HiGHS under MIT licence terms
Model status        : Infeasible
Traceback (most recent call last):
  File "/work/scripts/solve_network.py", line 1021, in <module>
    n = solve_network(n, config)
  File "/env/lib/python3.12/site-packages/linopy/model.py", line 1120, in solve
    raise ValueError(msg)
ValueError: Optimization failed: Status: warning. Termination condition: infeasible
"""

RULE_LOG_OOM = (
    "INFO: building the model\n"
    "slurmstepd: error: Detected 1 oom_kill event in StepId=5346061.batch. "
    "Some of the step tasks have been OOM Killed.\n"
)

SACCT_OOM = ("OUT_OF_MEMORY", "0:125", "None")
SACCT_NODE_FAIL = ("NODE_FAIL", "1:0", "Node failure")

# Matches no classification rule: no host, status code, solver or kill words.
RULE_LOG_NOISE = """\
INFO: reading the configuration
INFO: loaded 12 buses and 30 lines
INFO: writing results to results/networks/base.nc
Finished in 3.2 seconds
"""


def job_error_event(
    jobid: int,
    *,
    external_jobid: str | None,
    sections: Sequence[tuple[str, str, str]],
    sacct: tuple[str, str | None, str | None] | None,
) -> dict:
    """The `job_error` wire dict. Sections are `(kind, path, tail)`;
    `sacct` is `(state, exit_code, reason)` or None."""
    return {
        "event": "job_error",
        "jobid": jobid,
        "rule": "solve",
        "message": f"Error in rule solve: job {jobid} failed",
        "log": [path for kind, path, _ in sections if kind == "rule-log"],
        "shellcmd": None,
        "aux": {"external_jobid": external_jobid} if external_jobid else None,
        "external_jobid": external_jobid,
        "evidence": {
            "sections": [
                {
                    "kind": kind,
                    "path": path,
                    "size": len(tail.encode()),
                    "tail": tail,
                }
                for kind, path, tail in sections
            ],
            "signals": (
                {
                    "sacct": {
                        "state": sacct[0],
                        "exit_code": sacct[1],
                        "reason": sacct[2],
                    }
                }
                if sacct
                else {}
            ),
        },
    }


def write_sacct_stub(directory: Path, line: str, *, sleep: float = 0) -> Path:
    """An executable `sacct` that sleeps, then prints `line`."""
    directory.mkdir(parents=True, exist_ok=True)
    stub = directory / "sacct"
    stub.write_text(f"#!/bin/sh\nsleep {sleep}\necho '{line}'\n")
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    return stub
