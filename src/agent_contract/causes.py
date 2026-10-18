"""The cause classes a failed job is filed under.

A leaf module, stdlib only, shared by the agent and the backend.
"""

from typing import Literal, get_args

CauseClass = Literal[
    "config",
    "input-data",
    "solver",
    "resource-kill",
    "external-transient",
    "scheduler-infra",
    "unknown",
]

CAUSE_CLASSES: tuple[str, ...] = get_args(CauseClass)
