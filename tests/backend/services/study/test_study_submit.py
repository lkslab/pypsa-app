"""Submitting a study's bundle: the gate, the config, the run and its row."""

from __future__ import annotations

import os
import uuid
from typing import TYPE_CHECKING, Any

import pytest
import yaml
from sqlalchemy import select

import pypsa_app.backend.jobs as jobs_module
from pypsa_app.backend.database import new_session
from pypsa_app.backend.errors import ForbiddenError, UnprocessableError
from pypsa_app.backend.models import (
    AgentMonitor,
    AgentSession,
    MonitorKind,
    MonitorState,
    Project,
    ProjectRole,
    Run,
    StorePublishRequest,
    Study,
    StudyRun,
    User,
    utcnow,
)
from pypsa_app.backend.schemas.study import BundleReview, ReviewFinding
from pypsa_app.backend.services.agent.turn_actions import submit_session_bundle
from pypsa_app.backend.services.runs.dispatch import RunCreateParams, dispatch_run
from pypsa_app.backend.services.study.lifecycle import open_study_of
from pypsa_app.backend.services.study.review import bundle_hash, fold_for_review
from pypsa_app.backend.services.study.submit import submit_bundle
from pypsa_app.backend.workdir.paths import (
    WorkflowNotReadyError,
    project_dir,
    study_run_config_file,
    study_run_configfile,
)
from tests.support.knowledge import FIXTURE_TREE
from tests.support.study import (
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
    from pathlib import Path

    from sqlalchemy.orm import Session

# What the pypsa-eur profile renders to for the fixture workdir's config.
COMPOSED_TARGET = "resources/test/networks/composed_2050.nc"
RENDERED_TARGET = "results/test/networks/solved_2050.nc"
SPECS_CITATION = {"book": "specs", "card": "extraction", "rung": "L0"}

_PIXI_SHIM = """#!/bin/bash
if [ "$2" = "python" ]; then
  exit 0
fi
echo "snakemake starting"
echo "snakemake done"
exit 0
"""


@pytest.fixture
def pixi(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    shim = bindir / "pixi"
    shim.write_text(_PIXI_SHIM)
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Applied on both database legs, so `db`-only tests run in this mode too."""
    return {
        "mode": "server",
        "knowledge_dir": str(FIXTURE_TREE),
        "default_model": "alpha",
    }


def _study(
    db: Session,
    tmp_path: Path,
    bundle: dict[str, Any] | None = None,
    *,
    workflow_url: str | None = None,
    specs: dict[str, Any] | None = None,
    repo: Path | None = None,
) -> tuple[User, Project, AgentSession, Study]:
    user = db.scalar(select(User).where(User.username == "system"))
    repo = repo or local_git_repo(tmp_path)
    if workflow_url is None:
        project = registered_project(db, user, repo)
    else:
        project = registered_project(db, user, repo, workflow_url=workflow_url)
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    study = settle_all(
        db, study_for(db, session), GOOD_SPECS if specs is None else specs
    )
    study.bundle = bundle_doc() if bundle is None else bundle
    db.commit()
    return user, project, session, study


def _unprofiled(
    db: Session, tmp_path: Path, **invocation: Any
) -> tuple[User, Project, AgentSession, Study]:
    doc = bundle_doc(
        model="workflow",
        justified_by=SPECS_CITATION,
        invocation=invocation or None,
    )
    return _study(db, tmp_path, doc, workflow_url=FIXTURE_URL, specs=CORE_SPECS)


def test_a_review_fold_requests_a_publish_for_its_config_write(
    db: Session, tmp_path: Path, pixi: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "pypsa_app.backend.services.projects.publish.bucket", lambda: object()
    )
    user, project, session, _study_row = _study(db, tmp_path)

    fold = fold_for_review(db, editor_access(project, user), session)

    assert not fold.fails
    db.expire_all()
    assert db.scalars(select(StorePublishRequest.cause)).all() == ["write"]


async def test_submit_dispatches_a_run_with_the_folded_config(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, study = _study(db, tmp_path)
    backend = add_backend(db)

    submitted = await submit_bundle(
        db, editor_access(project, user), session, backend, require_review=False
    )
    run = submitted.run

    assert submitted.ordinal == 1
    assert run.study_id == study.id
    assert run.agent_session_id == session.id
    assert run.configfile == study_run_configfile(session.id, run.id)
    assert run.configfile == (
        f".pypsa-app/sessions/{session.id}/runs/{run.id}/config.yaml"
    )
    assert run.snakemake_args == [
        COMPOSED_TARGET,
        RENDERED_TARGET,
        "cell_capacity_factors",
        "availability_rasters",
    ]
    assert submitted.spec.targets == [
        COMPOSED_TARGET,
        RENDERED_TARGET,
        "cell_capacity_factors",
        "availability_rasters",
    ]

    on_disk = study_run_config_file(project, session.id, run.id)
    assert on_disk == project_dir(project) / run.configfile
    cfg = yaml.safe_load(on_disk.read_text())
    assert cfg["renewable"]["onwind"]["capacity_per_sqkm"] == 4.0
    assert cfg["solving"]["solver"]["name"] == "highs"


async def test_a_config_change_wins_over_the_profiles_base_config(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    extra = {
        "key": "solving.solver.name",
        "value": "cbc",
        "justified_by": {"book": "generation_conversion", "card": "wind", "rung": "L1"},
    }
    user, project, session, _ = _study(db, tmp_path, bundle_doc(extra_changes=[extra]))

    submitted = await submit_bundle(
        db,
        editor_access(project, user),
        session,
        add_backend(db),
        require_review=False,
    )

    cfg = yaml.safe_load(submitted.spec.config_text)
    assert cfg["solving"]["solver"]["name"] == "cbc"
    assert cfg["solving"]["solver"]["options"] == "highs-default"
    assert cfg["renewable"]["onwind"]["capacity_per_sqkm"] == 4.0


async def test_the_study_run_row_carries_the_snapshot_verify_and_trigger(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, study = _study(db, tmp_path)
    access = editor_access(project, user)
    backend = add_backend(db)

    first = await submit_bundle(db, access, session, backend, require_review=False)

    row = db.get(StudyRun, first.run.id)
    assert row is not None
    assert row.study_id == study.id
    assert row.bundle == study.bundle
    assert row.trigger is None
    assert row.verdict is None
    assert row.submitted_at is not None
    assert row.verify == [
        {"stage": "prepared", "path": COMPOSED_TARGET},
        {"stage": "solved", "path": RENDERED_TARGET},
    ]

    study.bundle = bundle_doc(
        value=5.0,
        trigger={"kind": "sensitivity", "prior_run_id": str(first.run.id)},
    )
    db.commit()
    second = await submit_bundle(db, access, session, backend, require_review=False)

    assert second.ordinal == 2
    assert second.run.id != first.run.id
    assert second.run.study_id == study.id
    second_row = db.get(StudyRun, second.run.id)
    assert second_row is not None
    assert second_row.trigger == "sensitivity"
    assert second_row.bundle["changes"][0]["value"] == 5.0
    # The first row keeps the bundle it was submitted with.
    db.refresh(row)
    assert row.bundle["changes"][0]["value"] == 4.0


async def test_the_second_submission_without_a_trigger_is_refused(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    access = editor_access(project, user)
    backend = add_backend(db)
    await submit_bundle(db, access, session, backend, require_review=False)

    with pytest.raises(UnprocessableError, match="trigger-missing"):
        await submit_bundle(db, access, session, backend, require_review=False)

    assert len(db.scalars(select(Run)).all()) == 1


async def test_a_failing_gate_dispatches_nothing(db: Session, tmp_path: Path) -> None:
    cited = {"book": "generation_conversion", "card": "nope", "rung": "L1"}
    user, project, session, _ = _study(db, tmp_path, bundle_doc(justified_by=cited))

    with pytest.raises(UnprocessableError, match="citation-unresolvable"):
        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            add_backend(db),
            require_review=False,
        )

    assert db.scalars(select(Run)).all() == []
    assert db.scalars(select(StudyRun)).all() == []
    assert not (
        project_dir(project) / ".pypsa-app" / "sessions" / str(session.id) / "runs"
    ).exists()


async def test_no_draft_dispatches_nothing(db: Session, tmp_path: Path) -> None:
    user, project, session, study = _study(db, tmp_path)
    study.bundle = None
    db.commit()

    with pytest.raises(UnprocessableError, match="bundle-missing"):
        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            add_backend(db),
            require_review=False,
        )

    assert db.scalars(select(Run)).all() == []


async def test_a_non_local_backend_is_refused(db: Session, tmp_path: Path) -> None:
    user, project, session, _ = _study(db, tmp_path)
    backend = add_backend(db, name="remote", local=False)

    with pytest.raises(UnprocessableError, match="local backend"):
        await submit_bundle(
            db, editor_access(project, user), session, backend, require_review=False
        )


async def test_a_viewer_is_refused(db: Session, tmp_path: Path) -> None:
    user, project, session, _ = _study(db, tmp_path)

    with pytest.raises(ForbiddenError):
        await submit_bundle(
            db,
            editor_access(project, user, role=ProjectRole.VIEWER),
            session,
            add_backend(db),
            require_review=False,
        )


async def test_a_provisioned_project_without_a_checkout_is_workflow_not_ready(
    db: Session, tmp_path: Path
) -> None:
    user = db.scalar(select(User).where(User.username == "system"))
    project = Project(name="p", workflow_url=FIXTURE_URL)
    db.add(project)
    db.commit()
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    study = settle_all(db, study_for(db, session), CORE_SPECS)
    study.bundle = bundle_doc(model="workflow", justified_by=SPECS_CITATION)
    db.commit()

    with pytest.raises(WorkflowNotReadyError):
        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            add_backend(db),
            require_review=False,
        )

    assert db.scalars(select(Run)).all() == []


async def test_a_registered_project_with_a_missing_directory_is_refused(
    db: Session, tmp_path: Path
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    project.path = str(tmp_path / "gone")
    db.commit()

    with pytest.raises(UnprocessableError, match="directory is unavailable"):
        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            add_backend(db),
            require_review=False,
        )


async def test_pull_is_the_layout_files_pull_plus_anchored_verify_paths(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    repo = local_git_repo(tmp_path)
    (repo / "workdir-layout.yaml").write_text("pull: [logs/**]\nkeep: [/resources/]\n")
    user, project, session, _ = _study(db, tmp_path, repo=repo)

    submitted = await submit_bundle(
        db,
        editor_access(project, user),
        session,
        add_backend(db),
        require_review=False,
    )

    verify = [v.path for v in submitted.spec.verify]
    assert RENDERED_TARGET in verify
    assert submitted.run.pull == ["logs/**", *(f"/{p}" for p in verify)]
    assert submitted.run.keep == ["/resources/"]


async def test_without_a_layout_file_the_run_pulls_everything(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _study(db, tmp_path)

    submitted = await submit_bundle(
        db,
        editor_access(project, user),
        session,
        add_backend(db),
        require_review=False,
    )

    assert submitted.run.pull is None
    assert submitted.run.keep == []


async def test_an_unprofiled_project_has_no_targets_or_verify(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _unprofiled(db, tmp_path)

    submitted = await submit_bundle(
        db,
        editor_access(project, user),
        session,
        add_backend(db),
        require_review=False,
    )

    assert submitted.spec.targets == []
    assert submitted.spec.verify == []
    assert yaml.safe_load(submitted.spec.config_text) == {
        "renewable": {"onwind": {"capacity_per_sqkm": 4.0}}
    }
    row = db.get(StudyRun, submitted.run.id)
    assert row is not None
    assert row.verify == []


async def test_an_unprofiled_project_renders_the_invocations_entries(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _unprofiled(
        db,
        tmp_path,
        extra_targets=["results/extra_{scenario.clusters}.nc"],
        verify_networks=[
            {"stage": "solved", "path": "results/n_{scenario.clusters}.nc"}
        ],
    )

    submitted = await submit_bundle(
        db,
        editor_access(project, user),
        session,
        add_backend(db),
        require_review=False,
    )

    assert submitted.spec.targets == ["results/extra_5.nc"]
    assert [(v.stage, v.path) for v in submitted.spec.verify] == [
        ("solved", "results/n_5.nc")
    ]


async def test_the_study_run_row_rides_the_runs_own_commit(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user, project, _, study = _study(db, tmp_path)
    access = editor_access(project, user)
    backend = add_backend(db)
    run_id = uuid.uuid4()
    study_run = StudyRun(
        run_id=run_id,
        study_id=study.id,
        bundle=study.bundle,
        verify=[],
        submitted_at=utcnow(),
    )
    params = RunCreateParams(workflow=project.path, run_id=run_id, study_run=study_run)

    run = await dispatch_run(db, access=access, backend=backend, params=params)

    with new_session() as fresh:
        stored = fresh.get(Run, run.id)
        assert stored is not None
        assert stored.study_id == study.id
        assert fresh.get(StudyRun, run.id) is not None


async def test_a_failed_dispatch_leaves_neither_the_run_nor_its_row(
    db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user, project, _, study = _study(db, tmp_path)
    run_id = uuid.uuid4()
    study_run = StudyRun(
        run_id=run_id,
        study_id=study.id,
        bundle=study.bundle,
        verify=[],
        submitted_at=utcnow(),
    )

    def boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("enqueue failed")

    monkeypatch.setattr(jobs_module, "enqueue", boom)

    with pytest.raises(RuntimeError, match="enqueue failed"):
        await dispatch_run(
            db,
            access=editor_access(project, user),
            backend=add_backend(db),
            params=RunCreateParams(
                workflow=project.path, run_id=run_id, study_run=study_run
            ),
        )
    db.rollback()

    with new_session() as fresh:
        assert fresh.get(Run, run_id) is None
        assert fresh.get(StudyRun, run_id) is None


# --- submit_session_bundle ------------------------------------------------------


async def test_session_submit_returns_the_run_and_arms_a_monitor(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    add_backend(db)

    body = await submit_session_bundle(
        db,
        editor_access(project, user),
        session,
        backend=None,
        require_review=False,
    )

    assert body.name == "bundle-o1"
    assert body.configfile == (
        f".pypsa-app/sessions/{session.id}/runs/{body.run_id}/config.yaml"
    )
    assert RENDERED_TARGET in body.targets
    assert body.ref == f':run{{id="{body.run_id}"}}'
    with new_session() as fresh:
        monitor = fresh.get(AgentMonitor, body.monitor_id)
        assert monitor is not None
        assert monitor.session_id == session.id
        assert monitor.subject_id == body.run_id
        assert monitor.kind == MonitorKind.RUN
        assert monitor.name == "bundle-o1"
        assert monitor.state == MonitorState.ARMED
    assert open_study_of(db, session.id) is not None


async def test_session_submit_with_no_bundle_yet_is_refused(
    db: Session, tmp_path: Path
) -> None:
    user, project, session, study = _study(db, tmp_path)
    study.bundle = None
    db.commit()
    add_backend(db)

    with pytest.raises(UnprocessableError, match="bundle-missing"):
        await submit_session_bundle(
            db,
            editor_access(project, user),
            session,
            backend=None,
            require_review=False,
        )


async def test_session_submit_on_a_cluster_only_install_is_the_local_only_refusal(
    db: Session, tmp_path: Path
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    add_backend(db, name="remote", local=False)

    with pytest.raises(UnprocessableError, match="local backend"):
        await submit_session_bundle(
            db,
            editor_access(project, user),
            session,
            backend=None,
            require_review=False,
        )


async def test_session_submit_beside_a_cluster_lands_on_local(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    local = add_backend(db)
    add_backend(db, name="zecm", local=False)

    body = await submit_session_bundle(
        db,
        editor_access(project, user),
        session,
        backend=None,
        require_review=False,
    )

    assert db.get(Run, body.run_id).backend_id == local.id


async def test_session_submit_naming_a_cluster_is_the_local_only_refusal(
    db: Session, tmp_path: Path
) -> None:
    user, project, session, _ = _study(db, tmp_path)
    add_backend(db)
    add_backend(db, name="zecm", local=False)

    with pytest.raises(UnprocessableError, match="local backend"):
        await submit_session_bundle(
            db,
            editor_access(project, user),
            session,
            backend="zecm",
            require_review=False,
        )


@pytest.mark.parametrize("workflow_error", [None, "clone failed"])
async def test_a_project_mid_clone_or_with_a_failed_clone_is_workflow_not_ready(
    db: Session, tmp_path: Path, workflow_error: str | None
) -> None:
    """The enqueue records `workflow_url` before any checkout (mid-clone or failed),
    so it can't gate."""
    user = db.scalar(select(User).where(User.username == "system"))
    project = Project(name="p", workflow_url=FIXTURE_URL, workflow_error=workflow_error)
    db.add(project)
    db.commit()
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()

    with pytest.raises(WorkflowNotReadyError):
        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            add_backend(db),
            require_review=False,
        )


# --- the review gate ------------------------------------------------------------


def _reviewed(study: Study, *findings: dict[str, Any], stale: bool = False) -> None:
    study.review = BundleReview(
        findings=[ReviewFinding(**f) for f in findings], plain_summary="ok"
    ).model_dump(mode="json")
    study.review_bundle_hash = "0" * 64 if stale else bundle_hash(study.bundle)


def _finding(severity: str, target: str = "frame") -> dict[str, Any]:
    return {
        "severity": severity,
        "target": target,
        "problem": "p",
        "evidence": "e",
    }


async def test_submit_with_exec_refuses_a_bundle_with_no_review(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _study(db, tmp_path)

    with pytest.raises(UnprocessableError, match="no review of this bundle"):
        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            add_backend(db),
            require_review=True,
        )

    assert db.scalars(select(Run)).all() == []


async def test_submit_with_exec_refuses_a_stale_review(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, study = _study(db, tmp_path)
    _reviewed(study, stale=True)
    db.commit()

    with pytest.raises(UnprocessableError, match="review is of an earlier bundle"):
        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            add_backend(db),
            require_review=True,
        )


async def test_submit_with_exec_refuses_an_open_blocking_finding(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, study = _study(db, tmp_path)
    _reviewed(study, _finding("blocking", "solver"), _finding("advisory"))
    db.commit()

    with pytest.raises(
        UnprocessableError, match=r"open blocking finding\(s\) on solver"
    ):
        await submit_bundle(
            db,
            editor_access(project, user),
            session,
            add_backend(db),
            require_review=True,
        )


async def test_an_advisory_only_current_review_submits_and_the_run_carries_it(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, study = _study(db, tmp_path)
    _reviewed(study, _finding("advisory"))
    db.commit()

    submitted = await submit_bundle(
        db,
        editor_access(project, user),
        session,
        add_backend(db),
        require_review=True,
    )

    row = db.get(StudyRun, submitted.run.id)
    assert row is not None
    assert row.review == study.review


async def test_submit_without_exec_proceeds_unreviewed(
    db: Session, tmp_path: Path, pixi: None
) -> None:
    user, project, session, _ = _study(db, tmp_path)

    submitted = await submit_bundle(
        db,
        editor_access(project, user),
        session,
        add_backend(db),
        require_review=False,
    )

    row = db.get(StudyRun, submitted.run.id)
    assert row is not None
    assert row.review is None
