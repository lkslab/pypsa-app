"""End-to-end pin of a failed job's stored fields.

Each case folds event batches through `apply_events`, runs `enrich_failed_jobs`
on each batch's failures against a dict-backed fake backend, and reads the
`RunJob` row back: `error_message`, `cause`, `cause_class` and `traceback`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.models import Project, Run, RunJobCauseClass, RunStatus
from pypsa_app.backend.services.runs.job_logs import TAIL_BYTES, enrich_failed_jobs
from pypsa_app.backend.services.runs.record import apply_events
from runner.events import JobError, RunEvent, Sacct, Section
from tests.support import evidence
from tests.support.events import TS, job_info, job_started

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

WORKDIR = "/data/projects/p1"
BARE = "Error in rule solve:"
OOM = "MemoryError: out of memory"
SOLVER_CAUSE = (
    "ValueError: Optimization failed: Status: warning. "
    "Termination condition: infeasible"
)


class _Files:
    """The tail-reading slice of `ComputeBackend`, over relative paths."""

    def __init__(self, files: dict[str, str]) -> None:
        self.files = files

    async def workdir_relative(self, workdir: str, path: str) -> str | None:
        return path

    async def read_workdir_tail(
        self, workdir: str, path: str, limit: int
    ) -> str | None:
        return self.files.get(path)


def _run(db: Session) -> Run:
    project = Project(name="p")
    db.add(project)
    db.flush()
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.RUNNING,
    )
    db.add(run)
    db.commit()
    return run


def _job_error(**fields: object) -> JobError:
    defaults: dict[str, object] = {
        "ts": TS,
        "jobid": 1,
        "message": BARE,
        "exception": None,
        "traceback": None,
        "log": [],
        "external_jobid": None,
        "sections": [],
        "sacct": None,
    }
    return JobError(**{**defaults, **fields})


def _enriched(path: str, tail: str) -> str:
    return f"== tail of {path} (last {TAIL_BYTES} bytes) ==\n{tail}"


@dataclass(frozen=True)
class Case:
    batches: list[list[RunEvent]]
    error_message: str | None
    cause: str | None
    cause_class: RunJobCauseClass | None
    traceback: str | None
    files: dict[str, str] = field(default_factory=dict)


async def _stored(db: Session, case: Case) -> tuple[object, ...]:
    run = _run(db)
    backend = _Files(case.files)
    for batch in case.batches:
        applied = apply_events(db, run, batch)
        await enrich_failed_jobs(backend, WORKDIR, applied.failures)  # type: ignore[arg-type]
        db.commit()
    db.expire_all()
    (job,) = db.get(Run, run.id).jobs
    return job.error_message, job.cause, job.cause_class, job.traceback


async def _assert_stored(db: Session, case: Case) -> None:
    assert await _stored(db, case) == (
        case.error_message,
        case.cause,
        case.cause_class,
        case.traceback,
    )


_SOLVER_LOG = [job_info(1), _job_error(log=["logs/a.log"])]

_PLUGIN_TAIL = evidence.RULE_LOG_OOM
_PLUGIN_SIZE = len(_PLUGIN_TAIL.encode())

CASES = {
    "exception-without-logs": Case(
        batches=[[job_info(1), _job_error(exception=OOM)]],
        error_message=f"{OOM}\n{BARE}",
        cause=OOM,
        cause_class=RunJobCauseClass.UNKNOWN,
        traceback=None,
    ),
    "log-tail-with-cause": Case(
        batches=[_SOLVER_LOG],
        files={"logs/a.log": evidence.RULE_LOG_SOLVER_INFEASIBLE},
        error_message=f"{SOLVER_CAUSE}\n{BARE}",
        cause=SOLVER_CAUSE,
        cause_class=RunJobCauseClass.SOLVER,
        traceback=_enriched("logs/a.log", evidence.RULE_LOG_SOLVER_INFEASIBLE),
    ),
    "log-tail-without-cause": Case(
        batches=[_SOLVER_LOG],
        files={"logs/a.log": evidence.RULE_LOG_NOISE},
        error_message=BARE,
        cause=None,
        cause_class=RunJobCauseClass.UNKNOWN,
        traceback=_enriched("logs/a.log", evidence.RULE_LOG_NOISE),
    ),
    "plugin-evidence": Case(
        batches=[
            [
                job_info(1),
                _job_error(
                    exception=OOM,
                    log=["logs/a.log"],
                    external_jobid="5346061",
                    sections=[
                        Section(
                            kind="rule-log",
                            path="logs/a.log",
                            size=_PLUGIN_SIZE,
                            tail=_PLUGIN_TAIL,
                        )
                    ],
                    sacct=Sacct(
                        state="OUT_OF_MEMORY", exit_code="0:125", reason="None"
                    ),
                ),
            ]
        ],
        error_message=f"{OOM}\n{BARE}",
        cause=OOM,
        cause_class=RunJobCauseClass.RESOURCE_KILL,
        traceback=(
            f"== tail of logs/a.log (last {_PLUGIN_SIZE} of {_PLUGIN_SIZE} bytes)"
            f" ==\n{_PLUGIN_TAIL}\n"
            "== scheduler verdict (sacct job 5346061) ==\n"
            "State: OUT_OF_MEMORY\nExitCode: 0:125\nReason: None"
        ),
    ),
    "plugin-noise-only": Case(
        batches=[
            [
                job_info(1),
                evidence.job_error_event(
                    1,
                    external_jobid=None,
                    sections=[("rule-log", "logs/a.log", evidence.RULE_LOG_NOISE)],
                    sacct=None,
                ),
            ]
        ],
        error_message="Error in rule solve: job 1 failed",
        cause=None,
        cause_class=RunJobCauseClass.UNKNOWN,
        traceback=(
            f"== tail of logs/a.log (last {len(evidence.RULE_LOG_NOISE.encode())}"
            f" of {len(evidence.RULE_LOG_NOISE.encode())} bytes) ==\n"
            f"{evidence.RULE_LOG_NOISE}"
        ),
    ),
    "no-exception-no-logs": Case(
        batches=[[job_info(1), _job_error()]],
        error_message=BARE,
        cause=None,
        cause_class=None,
        traceback=None,
    ),
    "replayed-drain-keeps-enrichment": Case(
        batches=[_SOLVER_LOG, _SOLVER_LOG],
        files={"logs/a.log": evidence.RULE_LOG_SOLVER_INFEASIBLE},
        error_message=f"{SOLVER_CAUSE}\n{BARE}",
        cause=SOLVER_CAUSE,
        cause_class=RunJobCauseClass.SOLVER,
        traceback=_enriched("logs/a.log", evidence.RULE_LOG_SOLVER_INFEASIBLE),
    ),
    "retry-clears-the-failed-attempt": Case(
        batches=[
            [
                job_info(1),
                _job_error(exception=OOM, log=["logs/a.log"]),
                job_started(1, ts=TS + timedelta(minutes=6)),
            ]
        ],
        files={"logs/a.log": evidence.RULE_LOG_SOLVER_INFEASIBLE},
        error_message=None,
        cause=None,
        cause_class=None,
        traceback=None,
    ),
}


@pytest.mark.parametrize("case", CASES.values(), ids=CASES.keys())
async def test_stored_failure_fields(db: Session, case: Case) -> None:
    await _assert_stored(db, case)


_OOM_THEN_LOG = [job_info(1), _job_error(exception=OOM, log=["logs/a.log"])]


async def test_exception_survives_a_tail_that_classifies_nothing(
    db: Session,
) -> None:
    await _assert_stored(
        db,
        Case(
            batches=[_OOM_THEN_LOG],
            files={"logs/a.log": evidence.RULE_LOG_NOISE},
            error_message=f"{OOM}\n{BARE}",
            cause=OOM,
            cause_class=RunJobCauseClass.UNKNOWN,
            traceback=_enriched("logs/a.log", evidence.RULE_LOG_NOISE),
        ),
    )


async def test_a_wrapper_cause_in_the_tail_adds_no_second_head(db: Session) -> None:
    await _assert_stored(
        db,
        Case(
            batches=[_OOM_THEN_LOG],
            files={"logs/a.log": evidence.RULE_LOG_SOLVER_INFEASIBLE},
            error_message=f"{OOM}\n{BARE}",
            cause=OOM,
            cause_class=RunJobCauseClass.SOLVER,
            traceback=_enriched("logs/a.log", evidence.RULE_LOG_SOLVER_INFEASIBLE),
        ),
    )
