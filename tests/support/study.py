"""Shared study fixtures: a registered local project, a study and its run rows,
and a failed run with one failed job."""

from __future__ import annotations

import subprocess
import uuid
from typing import TYPE_CHECKING, Any

import yaml
from sqlalchemy import select

from pypsa_app.backend.models import (
    AgentSession,
    BackendType,
    ComputeBackendRow,
    Project,
    ProjectMember,
    ProjectRole,
    Run,
    RunJob,
    RunJobCauseClass,
    RunJobStatus,
    RunStatus,
    Study,
    StudyRun,
    User,
    utcnow,
)
from pypsa_app.backend.schemas.study import (
    Bundle,
    ConfigChange,
    Invocation,
    Justification,
    Trigger,
    Verdict,
    VersionAnchor,
)
from pypsa_app.backend.workdir.paths import study_run_configfile
from tests.support.users import add_user

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from sqlalchemy.orm import Session

# The fixture registry's model, which the study tests run on.
MODEL = "alpha"
ALPHA_URL = "https://example.org/org/alpha"
EUR_URL = "https://github.com/LukasFrankenQ/pypsa-eur"
FIXTURE_URL = "http://gitserver/workflow.git"
# The key the repo's default config and consumer script both carry.
CHANGE_KEY = "renewable.onwind.capacity_per_sqkm"

# Every pre-bundle key a profiled pypsa-eur study settles.
GOOD_SPECS: dict[str, dict[str, Any]] = {
    "question": {
        "value": "What is the cheapest way to decarbonize heat in DE by 2040?",
        "why": "the user's framing, kept verbatim",
    },
    "model": {"value": "alpha", "why": "geography is Germany, in scope for alpha"},
    "countries": {"value": ["DE"], "why": "the user narrowed the study to Germany"},
    "topic_card": {
        "value": "heat-decarbonisation",
        "why": "the one topic card the study runs on",
    },
    "sectors": {"value": "all", "why": "the model's default coupling, kept"},
    "carriers": {
        "value": ["air-source-heat-pump"],
        "why": "the technology the question hinges on",
    },
    "foresight": {
        "value": "overnight",
        "why": "single-year is the default, no pathway cited",
    },
    "planning_horizons": {
        "value": [2040],
        "why": "single target year, matches overnight foresight",
    },
    "spatial_resolution": {"value": 5, "why": "five nodes keep the solve laptop-sized"},
    "temporal_resolution": {
        "value": "168h",
        "why": "weekly averaging, the question is not about time",
    },
    "emissions_target": {"value": None, "why": "the user wants an uncapped run"},
    "carbon_price": {
        "value": None,
        "why": "no explicit price, the cap alone constrains CO2",
    },
    "extraction": {
        "value": "system cost",
        "why": "the number that answers the question",
    },
    "scenarios": {
        "value": None,
        "why": "one case: the question asks for a level, not a comparison",
    },
    "policy": {
        "value": "the 2040 heat decarbonisation target, no subsidy in scope",
        "why": "the user named the target; subsidies are out of scope",
    },
}

# The five keys an unprofiled study settles before its first bundle.
CORE_SPECS: dict[str, dict[str, Any]] = {
    key: GOOD_SPECS[key]
    for key in ("question", "model", "extraction", "scenarios", "policy")
}


def bundle_doc(
    *,
    model: str = MODEL,
    key: str = CHANGE_KEY,
    value: Any = 4.0,
    justified_by: dict[str, str] | None = None,
    trigger: dict[str, Any] | None = None,
    invocation: dict[str, Any] | None = None,
    extra_changes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """A `Bundle` as the wire carries it: one config change citing the fixture
    wind card at L1 unless told otherwise."""
    doc: dict[str, Any] = {
        "model": model,
        "version_anchor": {"ref": "abc123", "date": "2026-01-01"},
        "changes": [
            {
                "key": key,
                "value": value,
                "justified_by": justified_by
                or {"book": "generation_conversion", "card": "wind", "rung": "L1"},
            },
            *(extra_changes or []),
        ],
    }
    if trigger is not None:
        doc["trigger"] = trigger
    if invocation is not None:
        doc["invocation"] = invocation
    return doc


def settle_all(
    db: Session, study: Study, specs: dict[str, dict[str, Any]] = GOOD_SPECS
) -> Study:
    """`study` with `specs` as its settled entries."""
    study.specs = dict(specs)
    db.commit()
    return study


def add_backend(
    db: Session, name: str = "local", *, local: bool = True
) -> ComputeBackendRow:
    """A committed active compute backend, local or a cluster."""
    backend = ComputeBackendRow(
        name=name,
        type=BackendType.LOCAL if local else BackendType.SLURM_SSH,
        is_active=True,
    )
    db.add(backend)
    db.commit()
    return backend


def local_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    for args in (
        ["git", "init", "-b", "main"],
        ["git", "config", "user.email", "t@example.invalid"],
        ["git", "config", "user.name", "t"],
    ):
        subprocess.run(args, cwd=repo, check=True, capture_output=True)
    (repo / "Snakefile").write_text("rule all:\n    shell: 'true'\n")
    (repo / "config").mkdir()
    (repo / "config" / "config.default.yaml").write_text(
        yaml.safe_dump(
            {
                "run": {"name": "test"},
                "planning_horizons": [2050],
                "scenario": {"opts": [""], "clusters": [5]},
                "solving": {"solver": {"name": "gurobi", "options": "gurobi"}},
                "renewable": {"onwind": {"capacity_per_sqkm": 3.0}},
            }
        )
    )
    (repo / "scripts").mkdir()
    (repo / "scripts" / "build_renewable_profiles.py").write_text(
        "cap = cfg['renewable']['onwind']['capacity_per_sqkm']\n"
        "solver = cfg['solving']['solver']['name']\n"
    )
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True
    )
    return repo


def registered_project(
    db: Session, user: User, repo: Path, workflow_url: str = ALPHA_URL
) -> Project:
    project = Project(
        name="p",
        path=str(repo),
        workflow_url=workflow_url,
        model_id="alpha" if workflow_url == ALPHA_URL else None,
    )
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


def study_for(db: Session, session: AgentSession) -> Study:
    """A fresh open study of `session`."""
    study = Study(project_id=session.project_id, session_id=session.id)
    db.add(study)
    db.commit()
    db.refresh(study)
    return study


def study_of(db: Session, project: Project) -> Study:
    """A fresh open study on a new session of `project`, owned by a new user."""
    user = add_user(db)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    return study_for(db, session)


def study_run(
    db: Session,
    *,
    study: Study,
    status: RunStatus = RunStatus.COMPLETED,
    verify: Iterable[tuple[str, str]] = (),
) -> Run:
    """A run of `study` with its `StudyRun` row, unsettled. `verify` is
    `(stage, path)` pairs."""
    run_id = uuid.uuid4()
    run = Run(
        id=run_id,
        project_id=study.project_id,
        agent_session_id=study.session_id,
        workflow="dummy",
        configfile=study_run_configfile(study.session_id, run_id),
        study_id=study.id,
        status=status,
    )
    db.add(run)
    db.flush()
    db.add(
        StudyRun(
            run_id=run_id,
            study_id=study.id,
            bundle={"model": MODEL},
            verify=[{"stage": stage, "path": path} for stage, path in verify],
            submitted_at=utcnow(),
        )
    )
    db.commit()
    db.refresh(run)
    return run


def failed_run_with_job(
    db: Session,
    tmp_path: Path,
    cause_class: RunJobCauseClass | None,
    cause: str | None = None,
) -> tuple[Run, Project, AgentSession]:
    user = db.scalar(select(User).where(User.username == "system"))
    project = registered_project(db, user, local_git_repo(tmp_path))
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    run = study_run(db, study=study_for(db, session), status=RunStatus.FAILED)
    if cause_class is not None:
        db.add(
            RunJob(
                run_id=run.id,
                snakemake_job_id=1,
                rule="solve",
                status=RunJobStatus.FAILED,
                cause_class=cause_class,
                cause=cause,
            )
        )
        db.commit()
        db.refresh(run)
    return run, project, session


def make_change(
    key: str = CHANGE_KEY,
    value: object = 4.0,
    *,
    book: str = "generation_conversion",
    card: str = "wind",
    rung: str = "L1",
) -> ConfigChange:
    """A config change citing one card rung."""
    return ConfigChange(
        key=key,
        value=value,
        justified_by=Justification(book=book, card=card, rung=rung),  # type: ignore[arg-type]
    )


def make_bundle(
    *changes: ConfigChange,
    trigger: Trigger | None = None,
    invocation: Invocation | None = None,
) -> Bundle:
    """A pypsa-eur bundle over ``changes``."""
    return Bundle(
        model=MODEL,
        version_anchor=VersionAnchor(ref="abc123", date="2026-01-01"),
        trigger=trigger,
        invocation=invocation,
        changes=list(changes),
    )


def fail_codes(verdict: Verdict) -> list[str]:
    """The codes of a verdict's fail-level findings."""
    return [f.code for f in verdict.findings if f.level == "fail"]
