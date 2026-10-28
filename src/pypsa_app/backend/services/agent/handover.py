"""The study's end: a passed submission's solved networks close the study.

The study is a skill Bob loads (`load_skill`); it ends itself here rather
than on the model's say-so: once a submission settles with every scenario
passed and a solved network, and each network's record is in the project
(run finalize converts a run's outputs in place), the session's recorded
load is dropped, which is what closes the study skill for the turns that
follow (`AgentSession.skills`), so the resume turn reads the landing's
results rather than the study's method. Anything short of that (a failed
verdict, a scenario whose only network is `prepared`, a record that never
converted) leaves the study open so its post-oracle failure path reports it.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pypsa_app.backend.kernel.workdir import record_rel_for
from pypsa_app.backend.services.agent.bundle import scenario_solved_paths
from pypsa_app.backend.services.agent.skills import close_study
from pypsa_app.backend.services.networks.store import optional_network

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Run
    from pypsa_app.backend.services.agent.bundle import SettledBundleRun

logger = logging.getLogger(__name__)

HANDOVER_LINE = (
    "The study is complete: networks {names} are in the project; the study is closed."
)
ANALYSE_LINE = (
    "Call analyse_results({run_id}) now, unasked: relay its [WARN] lines first "
    "(a case solved like the reference, a slack cap: results, never softened), "
    "then the headline numbers scenario against scenario, and say in one "
    "sentence that each network's figures are on its Results tab and the "
    "scenarios' comparisons on the run's Results tab."
)
UNSOLVED_LINE = "Scenarios without a solved network: {names}; the study stays open."
RECORD_MISSING_LINE = (
    "[FAIL] record-missing: {path}: the solved network has no record in the "
    "project; the study stays active."
)


def _already_closed(run: Run) -> bool:
    """Whether the run's study was closed already."""
    session = run.agent_session
    return session is not None and session.study_closed_at is not None


def complete_study(db: Session, run: Run, settled: SettledBundleRun) -> str | None:
    """End the study once a passed submission's solved networks are records.

    Returns the line to append to the resume text, or None when there is
    nothing to hand over: the run has no session or its study closed already,
    or the settlement is missing or did not pass. The run's outputs were
    converted into records by its own finalize, so this only checks they are
    there and closes; the resume must reach the chat whatever happens here.
    """
    session = run.agent_session
    if session is None or _already_closed(run):
        return None
    settlement = settled.settlement
    if settlement is None or settlement.verdict != "pass" or not settlement.results:
        return None

    unsolved = [
        result.name
        for result in settlement.results
        if result.network_stage != "solved" or result.network_path is None
    ]
    if unsolved:
        return UNSOLVED_LINE.format(names=", ".join(unsolved))

    # Every solved network the scenarios declare (a pathway's horizons too),
    # the settlement's own pick first; each must be a record in the project.
    declared = scenario_solved_paths(db, run)
    names: list[str] = []
    for result in settlement.results:
        picked = result.network_path or ""
        others = (p for p in declared.get(result.name, []) if p != picked)
        records: list[str] = []
        for path in (picked, *others):
            record_rel = record_rel_for(path)
            if optional_network(session.project, record_rel) is None:
                logger.warning(
                    "Study handover: no record for run %s output",
                    run.id,
                    extra={"run_id": str(run.id), "path": record_rel},
                )
                return RECORD_MISSING_LINE.format(path=record_rel)
            records.append(record_rel)
        names.append(f"{result.name}: {', '.join(records)}")

    close_study(db, run)
    db.commit()
    logger.info(
        "Study closed, its networks in the project",
        extra={"session_id": str(session.id), "run_id": str(run.id)},
    )
    return HANDOVER_LINE.format(names=", ".join(names))
