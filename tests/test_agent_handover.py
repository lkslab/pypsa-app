"""The study's end: a passed submission promotes its solved networks and
closes the study (`services/agent/handover.py`)."""

from __future__ import annotations

import asyncio
import shutil
import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.api.routes.agent import router as agent_router
from pypsa_app.backend.kernel.workdir import (
    create_session_dir,
    project_dir,
    session_dir,
)
from pypsa_app.backend.liveness import current_instance_id
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    MonitorKind,
    MonitorState,
    Network,
    Run,
    RunStatus,
    utcnow,
)
from pypsa_app.backend.referee.verdict import Verdict
from pypsa_app.backend.services.agent import bundle as bundle_module
from pypsa_app.backend.services.agent import handover as handover_module
from pypsa_app.backend.services.agent.bundle import SettledBundleRun, settle_bundle_run
from pypsa_app.backend.services.agent.handover import (
    HANDOVER_LINE,
    PROMOTE_FAILED_LINE,
    UNSOLVED_LINE,
    complete_study,
)
from pypsa_app.backend.services.agent.monitors import Delivery, arm_monitor
from pypsa_app.backend.services.agent.resume import start_resume_turn
from pypsa_app.backend.services.agent.turn_open import open_spec
from pypsa_app.backend.utils.refs import network_ref
from tests.helpers.agent import capture_turn_specs
from tests.test_agent_bundle import (
    AGENT_PREFIX,
    KNOWLEDGE_ROOT,
    _bundle_run,
    _bundle_text,
    _specs,
    _system_session,
    _write_manifest,
)

if TYPE_CHECKING:
    from pathlib import Path

    from fastapi import FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, Project, Run, User

SOLVED = "results/networks/solved.nc"
PREPARED = "results/networks/prepared.nc"


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(
        (agent_router, AGENT_PREFIX),
        mode="server",
        agent_service_url="http://agent:8000",
        agent_service_secret="test-secret",
        knowledge_root=KNOWLEDGE_ROOT,
    )


@pytest.fixture
def clean_asserts(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fixture card's solved-stage asserts fail against the fixture
    network; the handover is about the verdict, not the asserts."""
    monkeypatch.setattr(
        bundle_module,
        "check_network_asserts",
        lambda *_a, **_k: Verdict(checker="network-asserts"),
    )


def _fired_run_delivery(db: Session, session: AgentSession, run: Run) -> Delivery:
    """A run monitor on `run`, fired, claimed as the session's delivery: what
    the tick hands `start_resume_turn` once the submission settles."""
    monitor = arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name=run.configfile or "bundle",
        message="watching",
    )
    monitor.state = MonitorState.FIRED
    monitor.outcome = {
        "status": run.status.value,
        "exit_code": run.exit_code,
        "status_reason": None,
    }
    # Claimed the way claim_deliveries stamps it, or resume drops the turn.
    monitor.delivered_at = utcnow()
    monitor.claimed_by_instance_id = current_instance_id()
    db.commit()
    return Delivery(session_id=session.id, monitor_ids=[monitor.id])


def _study_session(
    db: Session, tmp_path: Path, nc_file: Path, *, stage: str, path: str
) -> tuple[User, Project, AgentSession, Run]:
    """A study session whose one-scenario submission verified `path` at
    `stage`; the network there is the importable sample, since the promotion
    writes a record of it."""
    user, project, session = _system_session(db, tmp_path)
    session.skills = ["study"]
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    dest = project_dir(project) / path
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(nc_file, dest)
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    _write_manifest(project, session.id, run, verify=[{"stage": stage, "path": path}])
    return user, project, session, run


def _networks_of(db: Session, run: Run) -> list[Network]:
    return list(db.scalars(select(Network).where(Network.source_run_id == run.id)))


@pytest.mark.usefixtures("app", "clean_asserts")
def test_a_passed_submission_promotes_its_solved_network_and_ends_the_study(
    db: Session, tmp_path: Path, nc_file: Path
) -> None:
    _user, project, session, run = _study_session(
        db, tmp_path, nc_file, stage="solved", path=SOLVED
    )

    settled = settle_bundle_run(db, run)
    assert settled.settlement is not None
    assert settled.settlement.results[0].network_stage == "solved"
    line = complete_study(db, run, settled)

    networks = _networks_of(db, run)
    assert len(networks) == 1
    network = networks[0]
    assert line == HANDOVER_LINE.format(names=f"study: {network.name} ({network.id})")
    assert network.project_id == project.id
    assert networks[0].source_path == SOLVED
    db.refresh(session)
    assert "study" not in session.skills


@pytest.mark.usefixtures("clean_asserts")
def test_the_resume_turn_after_a_handover_runs_without_the_study_skill(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
    nc_file: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _user, _project, session, run = _study_session(
        db, tmp_path, nc_file, stage="solved", path=SOLVED
    )
    calls = capture_turn_specs(monkeypatch)

    delivery = _fired_run_delivery(db, session, run)
    asyncio.run(start_resume_turn(delivery, app.state.turn_log))

    assert len(calls) == 1
    assert calls[0].skills == ()
    db.refresh(session)
    prompt_text = session.messages[0].parts["parts"][0]["text"]
    assert "Bundle verdict: pass" in prompt_text
    network = _networks_of(db, run)[0]
    assert (
        HANDOVER_LINE.format(names=f"study: {network.name} ({network.id})")
        in prompt_text
    )
    assert f"Imported networks: {network_ref(network.id)} ({network.name})" in (
        prompt_text
    )


@pytest.mark.usefixtures("app", "clean_asserts")
def test_a_pass_on_a_prepared_network_only_keeps_the_study_open(
    db: Session, tmp_path: Path, nc_file: Path
) -> None:
    _user, _project, session, run = _study_session(
        db, tmp_path, nc_file, stage="prepared", path=PREPARED
    )

    settled = settle_bundle_run(db, run)
    assert settled.settlement is not None
    assert settled.settlement.verdict == "pass"
    line = complete_study(db, run, settled)

    assert line == UNSOLVED_LINE.format(names="study")
    assert _networks_of(db, run) == []
    db.refresh(session)
    assert "study" in session.skills


@pytest.mark.usefixtures("app", "clean_asserts")
def test_a_failed_run_hands_nothing_over(
    db: Session, tmp_path: Path, nc_file: Path
) -> None:
    _user, _project, session, run = _study_session(
        db, tmp_path, nc_file, stage="solved", path=SOLVED
    )
    run.status = RunStatus.FAILED
    db.commit()

    settled = settle_bundle_run(db, run)
    assert settled.settlement is not None
    assert settled.settlement.verdict == "fail"

    assert complete_study(db, run, settled) is None
    assert _networks_of(db, run) == []
    db.refresh(session)
    assert "study" in session.skills


@pytest.mark.usefixtures("app", "clean_asserts")
def test_a_failed_promotion_keeps_the_study_active(
    db: Session, tmp_path: Path, nc_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _user, _project, session, run = _study_session(
        db, tmp_path, nc_file, stage="solved", path=SOLVED
    )

    def _boom(*_a: object, **_k: object) -> Network:
        msg = "disk full"
        raise OSError(msg)

    monkeypatch.setattr(handover_module, "promote_network", _boom)
    settled = settle_bundle_run(db, run)

    line = complete_study(db, run, settled)

    assert line == PROMOTE_FAILED_LINE.format(path=SOLVED)
    assert _networks_of(db, run) == []
    db.refresh(session)
    assert "study" in session.skills


@pytest.mark.usefixtures("app", "clean_asserts")
def test_a_run_handed_over_already_hands_nothing_over_again(
    db: Session, tmp_path: Path, nc_file: Path
) -> None:
    _user, _project, _session, run = _study_session(
        db, tmp_path, nc_file, stage="solved", path=SOLVED
    )
    settled = settle_bundle_run(db, run)
    assert complete_study(db, run, settled) is not None

    assert complete_study(db, run, settled) is None
    assert len(_networks_of(db, run)) == 1


@pytest.mark.usefixtures("app")
def test_a_settlement_that_never_resolved_hands_nothing_over(
    db: Session, tmp_path: Path, nc_file: Path
) -> None:
    _user, _project, session, run = _study_session(
        db, tmp_path, nc_file, stage="solved", path=SOLVED
    )

    assert complete_study(db, run, SettledBundleRun("infra", None)) is None
    db.refresh(session)
    assert "study" in session.skills


@pytest.mark.usefixtures("app")
def test_a_begun_study_without_a_recorded_load_opens_no_skills(
    db: Session, tmp_path: Path, nc_file: Path
) -> None:
    """The column is the whole skill set: a bundle run and a settled
    specs.yaml do not put the study in effect on their own."""
    _user, project, session, _run = _study_session(
        db, tmp_path, nc_file, stage="solved", path=SOLVED
    )
    session.skills = []
    db.commit()
    (session_dir(project, session.id) / "specs.yaml").write_text(_specs())

    spec = open_spec(
        db,
        session,
        AgentMessage(session_id=session.id, role="user", parts={}, status="completed"),
        prompt="hi",
        message_id=uuid.uuid4(),
    )

    assert spec.skills == ()
