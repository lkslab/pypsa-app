"""Per-run store tokens: minting, the stored hash and the post-run grace."""

import hashlib
import uuid
from datetime import timedelta

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.models import Project, Run, RunStatus
from pypsa_app.backend.models.base import utcnow
from pypsa_app.backend.services.runs.tokens import (
    RunGrant,
    mint_run_token,
    resolve_run_token,
)
from tests.support.settings import settings_override


@pytest.fixture
def db(engine_db: Session) -> Session:
    """The migrated session, parametrised over sqlite and postgres."""
    return engine_db


def _run(db: Session, status: RunStatus = RunStatus.RUNNING, **kwargs: object) -> Run:
    project = Project(name=f"p-{uuid.uuid4().hex[:8]}", workflow_sha="sha1")
    db.add(project)
    db.commit()
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="wf",
        status=status,
        **kwargs,
    )
    db.add(run)
    db.commit()
    return run


def test_mint_stores_only_the_hash(db: Session) -> None:
    run = _run(db)

    token = mint_run_token(db, run.id)
    db.commit()

    db.refresh(run)
    assert run.store_token_hash == hashlib.sha256(token.encode()).hexdigest()
    assert token not in (run.store_token_hash or "")


def test_a_live_run_resolves(db: Session) -> None:
    run = _run(db)
    token = mint_run_token(db, run.id)

    grant = resolve_run_token(db, token, now=utcnow())

    assert grant == RunGrant(run_id=run.id, project_id=run.project_id)


def test_a_settled_run_resolves_inside_the_grace_and_not_after(db: Session) -> None:
    done = utcnow()
    run = _run(db, RunStatus.COMPLETED, completed_at=done)
    token = mint_run_token(db, run.id)

    settings_override(
        mode="server",
        database_url="postgresql://x/y",
        redis_url="redis://localhost:6379/0",
        run_token_grace=60,
    )

    assert resolve_run_token(db, token, now=done + timedelta(seconds=60))
    assert resolve_run_token(db, token, now=done + timedelta(seconds=61)) is None


def test_an_unknown_token_is_none(db: Session) -> None:
    assert resolve_run_token(db, "nope", now=utcnow()) is None


def test_two_runs_get_distinct_tokens(db: Session) -> None:
    first, second = _run(db), _run(db)

    assert mint_run_token(db, first.id) != mint_run_token(db, second.id)


def test_an_unpublished_run_keeps_its_token_past_the_grace(db: Session) -> None:
    done = utcnow()
    run = _run(db, RunStatus.COMPLETED, completed_at=done, published=False)
    token = mint_run_token(db, run.id)

    settings_override(
        mode="server",
        database_url="postgresql://x/y",
        redis_url="redis://localhost:6379/0",
        run_token_grace=60,
    )

    assert resolve_run_token(db, token, now=done + timedelta(seconds=600))
    run.published = True
    db.commit()
    assert resolve_run_token(db, token, now=done + timedelta(seconds=600)) is None
