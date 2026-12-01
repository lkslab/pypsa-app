"""The study end to end over its rows: load, settle, bundle, gate, submit, settle,
post-oracle, close, reload. SQLite, no run executes."""

from __future__ import annotations

import os
from datetime import timedelta
from typing import TYPE_CHECKING, Any

import pytest
import yaml
from sqlalchemy import select

from pypsa_app.backend.models import (
    AgentSession,
    RunStatus,
    Study,
    StudyRun,
    User,
    utcnow,
)
from pypsa_app.backend.schemas.study import Bundle
from pypsa_app.backend.services.agent.skills import close_study_for_run, record_loads
from pypsa_app.backend.services.runs.status import transition
from pypsa_app.backend.services.study.edit import (
    check_study,
    settle_spec,
    write_bundle,
)
from pypsa_app.backend.services.study.gate import gate
from pypsa_app.backend.services.study.lifecycle import open_study_of
from pypsa_app.backend.services.study.stage import session_stage
from pypsa_app.backend.services.study.submit import submit_bundle
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.jobs import drain_jobs
from tests.support.knowledge import FIXTURE_TREE
from tests.support.networks import add_network
from tests.support.study import (
    ALPHA_URL,
    CORE_SPECS,
    FIXTURE_URL,
    GOOD_SPECS,
    add_backend,
    bundle_doc,
    local_git_repo,
    registered_project,
    settle_all,
    study_for,
)
from tests.support.users import editor_access

if TYPE_CHECKING:
    import uuid
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project

SPECS_CITATION = {"book": "specs", "card": "extraction", "rung": "L0"}

_PIXI_SHIM = """#!/bin/bash
if [ "$2" = "python" ]; then
  exit 0
fi
echo "snakemake done"
exit 0
"""


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Applied on both database legs, so `db`-only tests run in this mode too."""
    return {
        "mode": "server",
        "knowledge_dir": str(FIXTURE_TREE),
        "default_workflow": "alpha",
    }


@pytest.fixture
def pixi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    shim = bindir / "pixi"
    shim.write_text(_PIXI_SHIM)
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")


def _session(
    db: Session, tmp_path: Path, workflow_url: str = ALPHA_URL
) -> tuple[User, Project, AgentSession]:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = local_git_repo(tmp_path)
    project = registered_project(db, user, repo, workflow_url=workflow_url)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    return user, project, session


def _load_study(
    db: Session, session_id: uuid.UUID, *, started: timedelta = timedelta(seconds=-5)
) -> None:
    """The model's `load_skill study`, as the turn records it."""
    parts = [
        {
            "type": "tool-call",
            "name": "load_skill",
            "args": {"skill": "study"},
            "summary": "{}",
        }
    ]
    record_loads(db, session_id, parts, utcnow() + started)
    db.commit()


async def test_an_unprofiled_study_walks_from_load_to_close_and_reload(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session = _session(db, tmp_path, FIXTURE_URL)
    access = editor_access(project, user)

    _load_study(db, session.id)
    study = open_study_of(db, session.id)
    assert study is not None
    assert study.specs in (None, {})
    assert session_stage(db, session) == "scoping"

    for key, entry in CORE_SPECS.items():
        settle_spec(db, access, session, key, entry["value"], entry["why"])
    db.refresh(study)
    assert set(study.specs) == set(CORE_SPECS)

    checked = check_study(db, session)
    assert checked.stage == "pre-bundle"
    assert checked.passed, checked.specs.fail_lines()

    doc = bundle_doc(model="workflow", justified_by=SPECS_CITATION)
    verdict = write_bundle(db, access, session, Bundle.model_validate(doc))
    assert not verdict.failed, verdict.fail_lines()

    submitted = await submit_bundle(
        db, access, session, add_backend(db), require_review=False
    )
    run = submitted.run
    config = project_dir(project) / run.configfile
    assert config.name == "config.yaml"
    assert config.parent.name == str(run.id)
    assert (
        yaml.safe_load(config.read_text())["renewable"]["onwind"]["capacity_per_sqkm"]
        == bundle_doc()["changes"][0]["value"]
    )
    rows = db.scalars(select(StudyRun)).all()
    assert [r.run_id for r in rows] == [run.id]
    assert rows[0].verdict is None

    transition(db, run.id, RunStatus.COMPLETED, exit_code=0)
    db.commit()
    assert drain_jobs(kinds=("settle",)) == 1
    db.expire_all()
    row = db.get(StudyRun, run.id)
    assert row.verdict == "pass"
    assert [f["code"] for f in row.findings] == ["no-network-declared"]
    assert session_stage(db, session) == "post-oracle"

    # Close over a solved record planted in the workdir.
    row.verify = [{"stage": "solved", "path": add_network(project)}]
    db.commit()
    close_study_for_run(db, access, session, run.id)
    db.expire_all()
    closed = db.get(Study, study.id)
    assert closed.result_run_id == run.id
    assert closed.closed_at is not None
    assert db.get(AgentSession, session.id).skills == []

    # Reload: a fresh study with empty specs, the closed one untouched.
    _load_study(db, session.id, started=timedelta(seconds=5))
    fresh = open_study_of(db, session.id)
    assert fresh is not None
    assert fresh.id != study.id
    assert not fresh.specs
    assert db.get(Study, study.id).closed_at is not None
    assert len(db.scalars(select(Study)).all()) == 2


def _gated(
    db: Session, tmp_path: Path, workflow_url: str, specs: dict[str, Any]
) -> tuple[Project, Study, AgentSession]:
    tmp_path.mkdir(exist_ok=True)
    _user, project, session = _session(db, tmp_path, workflow_url)
    study = settle_all(db, study_for(db, session), specs)
    return project, study, session


def test_the_gate_holds_its_refusals_at_the_service_seam(
    db: Session, tmp_path: Path
) -> None:
    # A `code` kind is a schema error, not a gate finding.
    doc = bundle_doc()
    doc["changes"][0]["kind"] = "code"
    with pytest.raises(ValueError, match="config"):
        Bundle.model_validate(doc)

    # A profiled project with the fixture knowledge misses a citation.
    project, study, _ = _gated(db, tmp_path / "a", ALPHA_URL, GOOD_SPECS)
    cited = {"book": "generation_conversion", "card": "nope", "rung": "L1"}
    study.bundle = bundle_doc(justified_by=cited)
    db.commit()
    missing = gate(db, study, project).verdict
    assert [f.code for f in missing.findings if f.level == "fail"] == [
        "citation-unresolvable"
    ]

    # A key absent from the schema fails.
    study.bundle = bundle_doc(key="renewable.onwind.no_such_key")
    db.commit()
    absent = gate(db, study, project).verdict
    assert "key-not-in-schema" in [f.code for f in absent.findings if f.level == "fail"]

    # An unprofiled study skips citations and passes.
    project, study, _ = _gated(db, tmp_path / "b", FIXTURE_URL, CORE_SPECS)
    study.bundle = bundle_doc(model="workflow", justified_by=SPECS_CITATION)
    db.commit()
    unprofiled = gate(db, study, project).verdict
    assert not unprofiled.failed, unprofiled.fail_lines()
