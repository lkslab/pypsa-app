"""The job kinds a worker runs, as one table.

A rider kind is claimed with its carrier and counts under the carrier's cap.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from pypsa_app.backend.settings import JobKind  # noqa: TC001 Kind is a dataclass

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable

    from pypsa_app.backend.inloop import InLoopRunner
    from pypsa_app.backend.services.agent.turn_log import TurnLog
    from runner.calls.runtime import CallSurface


@dataclass(frozen=True)
class Runtime:
    """What the host hands the in-loop runners."""

    log: TurnLog
    exec: CallSurface | None


@dataclass(frozen=True)
class Kind:
    """How one job kind runs."""

    carrier: JobKind
    """The cap it counts under, itself unless a rider."""
    child: str | None = None
    """The module under ``worker.jobs`` whose ``entry`` is the subprocess entry of a
    child kind. A name, not an import, so a child loads only its own job's stack."""
    inloop: str | None = None
    """The module under ``worker.jobs`` whose ``entry`` is the runner factory of an
    in-loop kind."""


def _entry(module: str) -> Callable[..., Any]:
    return cast(
        "Callable[..., Any]", importlib.import_module(f"{__name__}.{module}").entry
    )


def child_entry(kind: JobKind) -> Callable[[uuid.UUID], int]:
    """The subprocess entry of a child kind, imported on first use."""
    module = KINDS[kind].child
    assert module is not None  # noqa: S101 callers pass only CHILD_KINDS
    return _entry(module)


KINDS: dict[JobKind, Kind] = {
    "run": Kind(carrier="run", child="run"),
    "task": Kind(carrier="task", child="task"),
    "settle": Kind(carrier="task", child="settle"),
    "reconcile": Kind(carrier="task", child="reconcile"),
    "turn": Kind(carrier="turn", inloop="turn"),
    "cell_run": Kind(carrier="cell_run", inloop="cell_run"),
    "delivery": Kind(carrier="turn", inloop="delivery"),
}
CHILD_KINDS: frozenset[JobKind] = frozenset(k for k, v in KINDS.items() if v.child)
INLOOP_KINDS: frozenset[JobKind] = frozenset(k for k, v in KINDS.items() if v.inloop)
# Kinds whose carrier is another kind.
RIDERS: dict[JobKind, JobKind] = {
    k: v.carrier for k, v in KINDS.items() if v.carrier != k
}


def runners(runtime: Runtime) -> dict[JobKind, InLoopRunner]:
    """The in-loop runner of every in-loop kind, bound to ``runtime``."""
    return {k: _entry(v.inloop)(runtime) for k, v in KINDS.items() if v.inloop}
