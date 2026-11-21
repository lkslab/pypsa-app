"""Helpers shared by the project route tests."""

import uuid

from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    AgentSession,
    Project,
    Report,
    Run,
    User,
)


def add_run(db: Session, project: Project, workflow: str = "wf") -> Run:
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow=workflow,
    )
    db.add(run)
    db.commit()
    return run


def add_report(db: Session, project: Project, name: str = "rep") -> Report:
    report = Report(
        project_id=project.id,
        name=name,
        slug=str(uuid.uuid4()),
    )
    db.add(report)
    db.commit()
    return report


def add_session(
    db: Session, owner: User, project: Project, name: str = "sess"
) -> AgentSession:
    session = AgentSession(
        user_id=owner.id,
        project_id=project.id,
        name=name,
    )
    db.add(session)
    db.commit()
    return session
