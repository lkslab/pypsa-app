"""The study's end: a passed submission whose solved networks are already
records closes the study (`services/agent/handover.py`)."""

from __future__ import annotations

import shutil
import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.kernel.workdir import (
    create_session_dir,
    project_dir,
    record_rel_for,
    session_dir,
)
from pypsa_app.backend.liveness import current_instance_id
from pypsa_app.backend.models import (
    AgentMessage,
    AgentSession,
    MonitorKind,
    MonitorState,
    Run,
    RunStatus,
    utcnow,
)
from pypsa_app.backend.referee.verdict import Verdict
from pypsa_app.backend.services.agent import bundle as bundle_module
from pypsa_app.backend.services.agent.bundle import SettledBundleRun, settle_bundle_run
from pypsa_app.backend.services.agent.handover import (
    ANALYSE_LINE,
    HANDOVER_LINE,
    RECORD_MISSING_LINE,
    UNSOLVED_LINE,
    complete_study,
)
from pypsa_app.backend.services.agent.monitors import Delivery, arm_monitor
from pypsa_app.backend.services.agent.resume import start_resume_turn
from pypsa_app.backend.services.agent.turn_open import open_spec
from pypsa_app.backend.services.networks.store import run_networks
from pypsa_app.backend.utils.refs import network_ref
from tests.helpers.agent import capture_opened_turns, opened_turn
from tests.helpers.networks import add_record_network, stamp_record
from tests.test_agent_bundle import (
    KNOWLEDGE_ROOT,
    _bundle_run,
    _bundle_text,
    _specs,
    _system_session,
    _write_manifest,
)

if TYPE_CHECKING:
    from pathlib import Path

    import pypsa
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import AgentSession, Project, Run, User

SOLVED = "results/networks/solved.nc"
PREPARED = "results/networks/prepared.nc"


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory(mode="server", knowledge_root=KNOWLEDGE_ROOT)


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
    db: Session,
    tmp_path: Path,
    nc_file: Path,
    sample_network: pypsa.Network,
    *,
    stage: str,
    path: str,
    converted: bool = True,
) -> tuple[User, Project, AgentSession, Run]:
    """A study session whose one-scenario submission verified `path` at
    `stage`. When `converted`, the record at its converted path is already
    there too, the way the run's own finalize would have left it; a solved
    network whose record never converted is the `converted=False` case.
    """
    user, project, session = _system_session(db, tmp_path)
    session.skills = ["study"]
    db.commit()
    sdir = create_session_dir(project, session.id)
    (sdir / "bundle.yaml").write_text(_bundle_text())
    dest = project_dir(project) / path
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(nc_file, dest)
    run = _bundle_run(db, user=user, project=project, session_id=session.id)
    if stage == "solved" and converted:
        rel = record_rel_for(path)
        add_record_network(project, rel, sample_network)
        stamp_record(project, rel, name="study", run_id=run.id)
    _write_manifest(project, session.id, run, verify=[{"stage": stage, "path": path}])
    return user, project, session, run


@pytest.mark.usefixtures("app", "clean_asserts")
def test_a_passed_submission_with_its_record_closes_the_study(
    db: Session, tmp_path: Path, nc_file: Path, sample_network: pypsa.Network
) -> None:
    _user, project, session, run = _study_session(
        db, tmp_path, nc_file, sample_network, stage="solved", path=SOLVED
    )

    settled = settle_bundle_run(db, run)
    assert settled.settlement is not None
    assert settled.settlement.results[0].network_stage == "solved"
    line = complete_study(db, run, settled)

    rel = record_rel_for(SOLVED)
    assert line == HANDOVER_LINE.format(names=f"study: {rel}")
    networks = run_networks(project, run.id)
    assert [n.path for n in networks] == [rel]
    db.refresh(session)
    assert "study" not in session.skills


@pytest.mark.usefixtures("app", "clean_asserts")
def test_a_pathways_handover_names_every_horizons_record(
    db: Session, tmp_path: Path, nc_file: Path, sample_network: pypsa.Network
) -> None:
    """A scenario solved over several horizons hands every horizon's record
    over, the settlement's pick first, each under the name the run stamped."""
    later = "results/networks/solved_2040.nc"
    _user, project, session, run = _study_session(
        db, tmp_path, nc_file, sample_network, stage="solved", path=SOLVED
    )
    dest = project_dir(project) / later
    shutil.copyfile(nc_file, dest)
    rel_later = record_rel_for(later)
    add_record_network(project, rel_later, sample_network)
    stamp_record(project, rel_later, name="solved_2040", run_id=run.id)
    _write_manifest(
        project,
        session.id,
        run,
        verify=[
            {"stage": "solved", "path": SOLVED},
            {"stage": "solved", "path": later},
        ],
    )

    settled = settle_bundle_run(db, run)
    line = complete_study(db, run, settled)

    rel = record_rel_for(SOLVED)
    assert line == HANDOVER_LINE.format(names=f"study: {rel}, {rel_later}")
    db.refresh(session)
    assert "study" not in session.skills


@pytest.mark.usefixtures("clean_asserts")
def test_the_resume_turn_after_a_handover_runs_without_the_study_skill(
    app: FastAPI,
    db: Session,
    tmp_path: Path,
    nc_file: Path,
    sample_network: pypsa.Network,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _user, _project, session, run = _study_session(
        db, tmp_path, nc_file, sample_network, stage="solved", path=SOLVED
    )
    calls = capture_opened_turns(monkeypatch)

    delivery = _fired_run_delivery(db, session, run)
    start_resume_turn(delivery)

    assert len(calls) == 1
    assert calls[0].skills == ()
    db.refresh(session)
    prompt_text = session.messages[0].parts["parts"][0]["text"]
    assert "Bundle verdict: pass" in prompt_text
    rel = record_rel_for(SOLVED)
    assert HANDOVER_LINE.format(names=f"study: {rel}") in prompt_text
    assert f"Networks from this run: {network_ref(rel)} (study)" in prompt_text
    # The handover's instruction rides on the message, not on Bob's prompt.
    assert ANALYSE_LINE.format(run_id=run.id) in prompt_text


@pytest.mark.usefixtures("app", "clean_asserts")
def test_a_pass_on_a_prepared_network_only_keeps_the_study_open(
    db: Session, tmp_path: Path, nc_file: Path, sample_network: pypsa.Network
) -> None:
    _user, _project, session, run = _study_session(
        db, tmp_path, nc_file, sample_network, stage="prepared", path=PREPARED
    )

    settled = settle_bundle_run(db, run)
    assert settled.settlement is not None
    assert settled.settlement.verdict == "pass"
    line = complete_study(db, run, settled)

    assert line == UNSOLVED_LINE.format(names="study")
    db.refresh(session)
    assert "study" in session.skills


@pytest.mark.usefixtures("app", "clean_asserts")
def test_a_failed_run_hands_nothing_over(
    db: Session, tmp_path: Path, nc_file: Path, sample_network: pypsa.Network
) -> None:
    _user, _project, session, run = _study_session(
        db, tmp_path, nc_file, sample_network, stage="solved", path=SOLVED
    )
    run.status = RunStatus.FAILED
    db.commit()

    settled = settle_bundle_run(db, run)
    assert settled.settlement is not None
    assert settled.settlement.verdict == "fail"

    assert complete_study(db, run, settled) is None
    db.refresh(session)
    assert "study" in session.skills


@pytest.mark.usefixtures("app", "clean_asserts")
def test_a_solved_network_whose_record_never_converted_keeps_the_study_active(
    db: Session, tmp_path: Path, nc_file: Path, sample_network: pypsa.Network
) -> None:
    _user, _project, session, run = _study_session(
        db,
        tmp_path,
        nc_file,
        sample_network,
        stage="solved",
        path=SOLVED,
        converted=False,
    )

    settled = settle_bundle_run(db, run)

    line = complete_study(db, run, settled)

    assert line == RECORD_MISSING_LINE.format(path=record_rel_for(SOLVED))
    db.refresh(session)
    assert "study" in session.skills


@pytest.mark.usefixtures("app", "clean_asserts")
def test_a_run_handed_over_already_hands_nothing_over_again(
    db: Session, tmp_path: Path, nc_file: Path, sample_network: pypsa.Network
) -> None:
    _user, project, _session, run = _study_session(
        db, tmp_path, nc_file, sample_network, stage="solved", path=SOLVED
    )
    settled = settle_bundle_run(db, run)
    assert complete_study(db, run, settled) is not None

    assert complete_study(db, run, settled) is None
    assert len(run_networks(project, run.id)) == 1


@pytest.mark.usefixtures("app")
def test_a_settlement_that_never_resolved_hands_nothing_over(
    db: Session, tmp_path: Path, nc_file: Path, sample_network: pypsa.Network
) -> None:
    _user, _project, session, run = _study_session(
        db, tmp_path, nc_file, sample_network, stage="solved", path=SOLVED
    )

    assert complete_study(db, run, SettledBundleRun("infra", None)) is None
    db.refresh(session)
    assert "study" in session.skills


@pytest.mark.usefixtures("app")
def test_a_begun_study_without_a_recorded_load_opens_no_skills(
    db: Session, tmp_path: Path, nc_file: Path, sample_network: pypsa.Network
) -> None:
    """The column is the whole skill set: a bundle run and a settled
    specs.yaml do not put the study in effect on their own."""
    _user, project, session, _run = _study_session(
        db, tmp_path, nc_file, sample_network, stage="solved", path=SOLVED
    )
    session.skills = []
    db.commit()
    (session_dir(project, session.id) / "specs.yaml").write_text(_specs())

    message_id = uuid.uuid4()
    open_spec(
        db,
        session,
        AgentMessage(
            session_id=session.id,
            role="user",
            parts={"version": 1, "parts": [{"type": "text", "text": "hi"}]},
        ),
        message_id=message_id,
    )

    assert opened_turn(db, message_id).skills == ()
