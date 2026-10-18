"""Shared bundle-run fixtures: a registered local project, a bundle run row,
its manifest, and a failed run with one failed job, in dev's submission
layout."""

from __future__ import annotations

import json
import subprocess
import uuid
from typing import TYPE_CHECKING

import yaml
from sqlalchemy import select

from pypsa_app.backend.kernel.workdir import (
    create_session_dir,
    submission_dir,
    submission_file_relpath,
)
from pypsa_app.backend.models import (
    AgentSession,
    Project,
    ProjectMember,
    ProjectRole,
    Run,
    RunJob,
    RunJobCauseClass,
    RunJobStatus,
    RunStatus,
    User,
)

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

MODEL = "pypsa-eur"
EUR_URL = "https://github.com/lkslab/pypsa-eur"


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
    db: Session, user: User, repo: Path, workflow_url: str = EUR_URL
) -> Project:
    project = Project(name="p", path=str(repo), workflow_url=workflow_url)
    project.members.append(ProjectMember(user_id=user.id, role=ProjectRole.OWNER))
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


def bundle_run(
    db: Session,
    *,
    user: User,
    project: Project | None,
    session_id: uuid.UUID,
    submission: int = 1,
    status: RunStatus = RunStatus.COMPLETED,
) -> Run:
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id if project is not None else None,
        agent_session_id=session_id,
        workflow="dummy",
        configfile=submission_file_relpath(session_id, submission, "config.yaml"),
        kind="bundle",
        status=status,
    )
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def write_manifest(
    project: Project,
    session_id: uuid.UUID,
    submission: int,
    run: Run,
    *,
    verify: list[dict],
) -> None:
    """A manifest whose one `study` scenario checks `verify`."""
    manifest = {
        "version": 4,
        "run_id": str(run.id),
        "submission": submission,
        "model": MODEL,
        "methods": [],
        "bundle_sha256": "test",
        "configfile": run.configfile,
        "scenarios_file": submission_file_relpath(
            session_id, submission, "scenarios.yaml"
        ),
        "run_names": ["study"],
        "shared_resources": {
            "policy": "base",
            "exclude": [],
            "reason": "test",
            "unshared_keys": [],
        },
        "targets": [],
        "scenarios": [
            {
                "name": "study",
                "verify": verify,
                "verdict": None,
                "findings": [],
                "network_path": None,
            }
        ],
        "created": "2026-01-01T00:00:00+00:00",
        "verdict": None,
        "findings": [],
        "failed_scenarios": [],
        "settled_at": None,
    }
    path = submission_dir(project, session_id, submission) / "manifest.json"
    path.write_text(json.dumps(manifest))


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
    # Settlement reads the session's bundle; one that no longer parses
    # leaves the failed job's cause to decide the verdict.
    (create_session_dir(project, session.id) / "bundle.yaml").write_text("{}\n")
    run = bundle_run(
        db, user=user, project=project, session_id=session.id, status=RunStatus.FAILED
    )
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
    write_manifest(project, session.id, 1, run, verify=[])
    return run, project, session
