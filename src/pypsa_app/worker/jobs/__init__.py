"""The job kinds a worker runs, as one table.

A job kind counts under the cap of its carrier, the capacity it rides on.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, cast

from pypsa_app.backend.settings import Capacity, JobKind  # noqa: TC001 dataclass

if TYPE_CHECKING:
    import uuid
    from collections.abc import Callable

    from pypsa_app.backend.inloop import InLoopRunner
    from pypsa_app.backend.services.agent.session_log import SessionLog
    from runner.calls.runtime import CallSurface


@dataclass(frozen=True)
class Runtime:
    """What the host hands the in-loop runners."""

    log: SessionLog
    exec: CallSurface | None


@dataclass(frozen=True)
class Kind:
    """How one job kind runs."""

    carrier: Capacity
    """The capacity whose cap it counts under."""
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
    "settle": Kind(carrier="task", child="settle"),
    "reconcile": Kind(carrier="task", child="reconcile"),
    "clone": Kind(carrier="task", child="clone"),
    "fill": Kind(carrier="task", child="fill"),
    "publish": Kind(carrier="task", child="publish"),
    "proposal": Kind(carrier="task", child="proposal"),
    "turn": Kind(carrier="turn", inloop="turn"),
    "delivery": Kind(carrier="turn", inloop="delivery"),
}
CHILD_KINDS: frozenset[JobKind] = frozenset(k for k, v in KINDS.items() if v.child)
INLOOP_KINDS: frozenset[JobKind] = frozenset(k for k, v in KINDS.items() if v.inloop)
CARRIER: dict[JobKind, Capacity] = {k: v.carrier for k, v in KINDS.items()}


def runners(runtime: Runtime) -> dict[JobKind, InLoopRunner]:
    """The in-loop runner of every in-loop kind, bound to ``runtime``."""
    return {k: _entry(v.inloop)(runtime) for k, v in KINDS.items() if v.inloop}
