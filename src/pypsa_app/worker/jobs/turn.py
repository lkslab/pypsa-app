"""The `turn` job: the in-loop runner that drives one assistant turn."""

from __future__ import annotations

from functools import partial
from typing import TYPE_CHECKING

from pypsa_app.backend.agent.turn_job import TurnState, begin, run
from pypsa_app.backend.inloop import JobRef, JobSignals, Outcomes, drive
from pypsa_app.backend.services.agent.turn_sink import TurnSink

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.inloop import InLoopRunner
    from pypsa_app.backend.schemas.turn import Outcome
    from pypsa_app.backend.services.agent.session_log import SessionLog
    from pypsa_app.backend.services.agent.turn_input import TurnInput
    from pypsa_app.worker.jobs import Runtime
    from runner.calls.runtime import CallSurface


async def run_turn(
    job: JobRef,
    signals: JobSignals,
    *,
    log: SessionLog,
    exec: CallSurface | None,  # noqa: A002 the runner kwarg, a call surface
) -> None:
    """Claim and run the turn of ``job.ref_id``."""
    state = TurnState()

    async def run_one(turn: TurnInput, sink: TurnSink, signals: JobSignals) -> Outcome:
        return await run(turn, sink, signals, surface=exec, state=state)

    async def begin_one(ref_id: uuid.UUID) -> TurnInput | None:
        return await begin(ref_id, log=log, exec_on=exec is not None)

    await drive(
        job,
        signals,
        kind="turn",
        begin=begin_one,
        sink=lambda turn: TurnSink(
            log, turn.session_id, turn.message_id, parts=turn.parts
        ),
        run=run_one,
        outcomes=Outcomes(
            error="error",
            drain="interrupted",
            cancel=lambda: state.outcome if state.answered else "cancelled",
        ),
    )


def entry(runtime: Runtime) -> InLoopRunner:
    """The `turn` runner bound to the host's turn log and call surface."""
    return partial(run_turn, log=runtime.log, exec=runtime.exec)
