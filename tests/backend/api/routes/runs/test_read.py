"""Run routes: detail payload, list shape, monitored flags and list visibility."""

import uuid
from datetime import UTC, datetime

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    AgentSession,
    ComputeBackendRow,
    LedgerEntry,
    LedgerKind,
    Meter,
    MonitorKind,
    Project,
    ProjectRole,
    Run,
    RunJob,
    RunJobCache,
    RunJobCauseClass,
    RunJobStatus,
    RunStatus,
    User,
)
from pypsa_app.backend.services.agent import monitors as monitors_module
from pypsa_app.backend.services.runs import compute
from pypsa_app.backend.services.runs.status import REASON_BUDGET
from tests.backend.api.routes.runs.helpers import (
    _add_hpc_backend,
    add_pinned_project,
    add_run,
    captured_statements,
)
from tests.support.settings import settings_override
from tests.support.study import study_of
from tests.support.users import (
    add_member,
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)

# ---------------------------------------------------------------------------
# Detail payload
# ---------------------------------------------------------------------------


def test_list_runs_shape(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)

    res = TestClient(app).get("/runs/")

    assert res.status_code == 200
    body = res.json()
    assert [r["id"] for r in body["data"]] == [str(run.id)]
    assert body["meta"]["total"] == 1
    assert body["meta"]["statuses"] == ["COMPLETED"]
    assert body["meta"]["workflows"] == ["pypsa-eur"]


def test_get_own_run(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["id"] == str(run.id)
    assert body["status"] == "COMPLETED"
    assert "owner" not in body
    assert body["backend"]["name"] == "local"
    assert "networks" not in body


def _spend(db: Session, run: Run, amount: int) -> None:
    user = add_user(db)
    db.add(
        LedgerEntry(
            user_id=user.id,
            project_id=run.project_id,
            kind=LedgerKind.USAGE,
            meter=Meter.EXEC,
            amount=-amount,
            quantity=1,
            source_kind="run",
            source_id=str(run.id),
        )
    )
    db.commit()


def test_run_cost_on_detail_and_list(app: FastAPI, db: Session) -> None:
    settings_override(billing_exec_cpu_hour_rate=0.5)
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    free = add_run(db, project)
    _spend(db, run, 700)

    client = TestClient(app)

    spent = {"amount": 700, "currency": "EUR", "unpriced": []}
    nothing = {"amount": 0, "currency": "EUR", "unpriced": []}
    assert client.get(f"/runs/{run.id}").json()["cost"] == spent
    assert client.get(f"/runs/{free.id}").json()["cost"] == nothing
    listed = {r["id"]: r["cost"] for r in client.get("/runs/").json()["data"]}
    assert listed == {str(run.id): spent, str(free.id): nothing}


@pytest.mark.parametrize("direction", ["asc", "desc"])
def test_runs_list_sorts_by_cost(app: FastAPI, db: Session, direction: str) -> None:
    project = add_project(db, admin_user(db))
    big = add_run(db, project)
    small = add_run(db, project)
    free = add_run(db, project)
    _spend(db, big, 900)
    _spend(db, small, 100)
    ids = {"big": str(big.id), "small": str(small.id), "free": str(free.id)}

    res = TestClient(app).get(f"/runs/?sort_by=cost&sort_dir={direction}")

    order = [r["id"] for r in res.json()["data"]]
    expected = ["free", "small", "big"]
    if direction == "desc":
        expected.reverse()
    assert order == [ids[n] for n in expected]


def test_run_cancelled_for_budget_is_a_server_flag(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    budget = add_run(db, project, status=RunStatus.CANCELLED)
    budget.status_reason = REASON_BUDGET
    plain = add_run(db, project, status=RunStatus.CANCELLED)
    plain.status_reason = "Cancelled by the user"
    failed = add_run(db, project, status=RunStatus.FAILED)
    failed.status_reason = REASON_BUDGET
    db.commit()

    client = TestClient(app)

    assert client.get(f"/runs/{budget.id}").json()["cancelled_for_budget"] is True
    assert client.get(f"/runs/{plain.id}").json()["cancelled_for_budget"] is False
    listed = {r["id"]: r for r in client.get("/runs/").json()["data"]}
    assert listed[str(budget.id)]["cancelled_for_budget"] is True
    assert listed[str(plain.id)]["cancelled_for_budget"] is False
    assert listed[str(failed.id)]["cancelled_for_budget"] is False


def test_run_core_seconds_sums_compute_and_exec_rows(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    bare = add_run(db, project)
    user = add_user(db)
    for meter, quantity in ((Meter.COMPUTE, 30), (Meter.EXEC, 12.5)):
        db.add(
            LedgerEntry(
                user_id=user.id,
                project_id=run.project_id,
                kind=LedgerKind.USAGE,
                meter=meter,
                unit="core_second",
                amount=-1,
                quantity=quantity,
                source_kind="run",
                source_id=str(run.id),
            )
        )
    db.commit()

    client = TestClient(app)

    assert client.get(f"/runs/{run.id}").json()["core_seconds"] == 42.5
    assert client.get(f"/runs/{bare.id}").json()["core_seconds"] is None


_FINISH = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def _failed_job(
    run: Run, jobid: int, finished_at: datetime | None, **fields: object
) -> RunJob:
    return RunJob(
        run_id=run.id,
        snakemake_job_id=jobid,
        rule=f"rule_{jobid}",
        status=RunJobStatus.FAILED,
        finished_at=finished_at,
        error_message=f"error {jobid}",
        **fields,
    )


def test_get_run_failed_job_is_the_null_finish_one_over_set_finishes(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project, status=RunStatus.FAILED)
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule="done",
            status=RunJobStatus.COMPLETED,
            finished_at=None,
        )
    )
    db.add(_failed_job(run, 2, _FINISH))
    db.add(_failed_job(run, 3, _FINISH))
    db.add(
        _failed_job(
            run,
            4,
            None,
            wildcards={"clusters": "37"},
            traceback="Traceback ...",
            log_path="logs/rule_4.log",
            scheduler_job_id="991",
            cause_class=RunJobCauseClass.RESOURCE_KILL,
            cause="oom",
        )
    )
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    assert res.json()["failed_job"] == {
        "snakemake_job_id": 4,
        "rule": "rule_4",
        "wildcards": {"clusters": "37"},
        "error_message": "error 4",
        "traceback": "Traceback ...",
        "log_path": "logs/rule_4.log",
        "scheduler_job_id": "991",
        "cause_class": "resource-kill",
        "cause": "oom",
    }


def test_get_run_failed_job_breaks_equal_finishes_by_lowest_job_id(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project, status=RunStatus.FAILED)
    db.add(_failed_job(run, 7, _FINISH))
    db.add(_failed_job(run, 3, _FINISH))
    db.add(_failed_job(run, 5, _FINISH.replace(hour=13)))
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}")

    failed_job = res.json()["failed_job"]
    assert failed_job["snakemake_job_id"] == 3
    assert failed_job["error_message"] == "error 3"


def test_get_run_failed_job_is_null_without_a_failed_job(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule="done",
            status=RunJobStatus.COMPLETED,
        )
    )
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    assert res.json()["failed_job"] is None


def test_a_plain_run_has_no_study_id_and_a_study_run_carries_its_study(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    plain = add_run(db, project)
    study_run = add_run(db, project)
    study_run.study_id = study_of(db, project).id
    db.commit()
    client = TestClient(app)

    assert client.get(f"/runs/{plain.id}").json()["study_id"] is None
    assert client.get(f"/runs/{study_run.id}").json()["study_id"] == str(
        study_run.study_id
    )
    listed = {r["id"]: r["study_id"] for r in client.get("/runs/").json()["data"]}
    assert listed == {str(plain.id): None, str(study_run.id): str(study_run.study_id)}


def test_get_own_run_carries_exit_code(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    run.exit_code = 0
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    assert res.json()["exit_code"] == 0


def test_get_run_status_reason_is_null_for_a_fresh_run(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    assert res.json()["status_reason"] is None


def test_get_run_and_list_row_carry_telemetry_missing(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    fresh = add_run(db, project)
    flagged = add_run(db, project)
    flagged.telemetry_missing = True
    db.commit()
    client = TestClient(app)

    assert client.get(f"/runs/{fresh.id}").json()["telemetry_missing"] is None
    assert client.get(f"/runs/{flagged.id}").json()["telemetry_missing"] is True
    rows = {r["id"]: r for r in client.get("/runs/").json()["data"]}
    assert rows[str(fresh.id)]["telemetry_missing"] is None
    assert rows[str(flagged.id)]["telemetry_missing"] is True


def test_get_run_carries_stored_status_reason(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    run.status_reason = "The run exceeded the maximum allowed duration and was stopped"
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    assert (
        res.json()["status_reason"]
        == "The run exceeded the maximum allowed duration and was stopped"
    )


def test_run_responses_carry_agent_session_id(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    session = AgentSession(user_id=owner.id, project_id=project.id)
    db.add(session)
    db.commit()
    agent_run = add_run(db, project)
    agent_run.agent_session_id = session.id
    db.commit()
    manual_run = add_run(db, project)

    client = TestClient(app)
    detail = client.get(f"/runs/{agent_run.id}").json()
    assert detail["agent_session_id"] == str(session.id)

    data = client.get("/runs/").json()["data"]
    listed = {r["id"]: r["agent_session_id"] for r in data}
    assert listed[str(agent_run.id)] == str(session.id)
    assert listed[str(manual_run.id)] is None


def _arm_monitor(db: Session, user: User, project: Project, run: Run) -> None:
    session = AgentSession(user_id=user.id, project_id=project.id)
    db.add(session)
    db.commit()
    monitors_module.arm_monitor(
        db,
        session=session,
        kind=MonitorKind.RUN,
        subject_id=run.id,
        name="run",
        message="watching the run",
    )


def test_list_shows_monitored_true_for_the_caller_with_an_armed_monitor(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    run = add_run(db, project)
    _arm_monitor(db, owner, project, run)

    res = TestClient(app).get("/runs/")

    listed = {r["id"]: r["monitored"] for r in res.json()["data"]}
    assert listed[str(run.id)] is True


def test_list_shows_monitored_false_for_a_different_member(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    run = add_run(db, project)
    _arm_monitor(db, owner, project, run)
    other = add_user(db)
    add_member(db, project, other)
    authenticate_as(app, other)

    res = TestClient(app).get("/runs/")

    listed = {r["id"]: r["monitored"] for r in res.json()["data"]}
    assert listed[str(run.id)] is False


def test_get_run_monitored_matches_the_list_value(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    run = add_run(db, project)
    _arm_monitor(db, owner, project, run)

    client = TestClient(app)
    detail = client.get(f"/runs/{run.id}").json()
    listed = {r["id"]: r["monitored"] for r in client.get("/runs/").json()["data"]}

    assert detail["monitored"] is True
    assert listed[str(run.id)] is True


def test_get_run_for_an_inflight_hpc_run_returns_the_row_without_touching_the_client(
    app: FastAPI, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GET must never touch the backend for an HPC run."""
    owner = admin_user(db)
    hpc_backend = _add_hpc_backend(db)
    project = add_pinned_project(db, owner, "https://example.invalid/wf.git")
    run = Run(
        id=uuid.uuid4(),
        backend_id=hpc_backend.id,
        project_id=project.id,
        workflow="pypsa-eur",
        status=RunStatus.RUNNING,
        total_job_count=9,
        jobs_finished=4,
    )
    db.add(run)
    db.commit()

    def _boom(_row: ComputeBackendRow) -> None:
        msg = "get_run must not touch the backend for an HPC run"
        raise AssertionError(msg)

    compute.resolver.install(_boom)

    res = TestClient(app).get(f"/runs/{run.id}")

    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "RUNNING"
    assert body["total_job_count"] == 9
    assert body["jobs_finished"] == 4


def test_invalid_filter_q_is_422(app: FastAPI) -> None:
    res = TestClient(app).get("/runs/", params={"filter_q": "not json"})

    assert res.status_code == 422


def test_disallowed_sort_by_is_422(app: FastAPI) -> None:
    res = TestClient(app).get("/runs/", params={"sort_by": "bogus"})

    assert res.status_code == 422
    assert "Cannot sort by" in res.json()["detail"]


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------


def test_list_shows_member_and_instance_visible_projects_only(
    app: FastAPI, db: Session
) -> None:
    caller = add_user(db)
    member_project = add_project(db, add_user(db), name="member")
    add_member(db, member_project, caller, ProjectRole.VIEWER)
    add_run(db, member_project, workflow="mine")
    open_project = add_project(db, add_user(db), instance_visible=True, name="open")
    add_run(db, open_project, workflow="open-run")
    private_project = add_project(db, add_user(db), name="private")
    add_run(db, private_project, workflow="hidden")
    authenticate_as(app, caller)

    res = TestClient(app).get("/runs/")

    assert res.status_code == 200
    body = res.json()
    assert {r["workflow"] for r in body["data"]} == {"mine", "open-run"}
    # The filter dropdowns are scoped by the same predicate as the rows.
    assert set(body["meta"]["workflows"]) == {"mine", "open-run"}


def test_admin_ordinary_list_is_the_same_as_a_members(
    app: FastAPI, db: Session
) -> None:
    """The ordinary list has no admin bypass, a private project stays hidden
    even from an admin who is not a member of it."""
    add_run(db, add_project(db, add_user(db), name="private"), workflow="hidden")

    res = TestClient(app).get("/runs/")

    assert res.status_code == 200
    assert res.json()["data"] == []


def test_list_meta_carries_no_owners_facet(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    add_run(db, add_project(db, owner), workflow="mine")

    res = TestClient(app).get("/runs/")

    assert "owners" not in res.json()["meta"]


def test_list_filters_by_project(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    inside = add_run(db, project, workflow="inside")
    add_run(db, add_project(db, owner, name="other"), workflow="elsewhere")

    res = TestClient(app).get(
        "/runs/",
        params={
            "filter_q": f'{{"type":"in","field":"project","values":["{project.id}"]}}'
        },
    )

    assert [r["workflow"] for r in res.json()["data"]] == [inside.workflow]


def test_list_does_not_query_jobs_or_networks_per_row(
    app: FastAPI, db: Session
) -> None:
    """``RunListResponse.data`` is ``RunSummary``, which never serializes jobs,
    so a run with many job rows must not cost the list an extra per-row query."""
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    for i in range(20):
        db.add(
            RunJob(
                run_id=run.id,
                snakemake_job_id=i,
                rule="solve_network",
                status=RunJobStatus.COMPLETED,
            )
        )
    db.commit()

    with captured_statements() as statements:
        res = TestClient(app).get("/runs/")

    assert res.status_code == 200
    assert [r["id"] for r in res.json()["data"]] == [str(run.id)]
    assert statements.touching("run_jobs") == []


def _run_with_job_rows(db: Session, status: RunStatus = RunStatus.FAILED) -> Run:
    run = add_run(db, add_project(db, admin_user(db)), status=status)
    for jobid in range(5):
        db.add(
            RunJob(
                run_id=run.id,
                snakemake_job_id=jobid,
                rule="solve_network",
                status=RunJobStatus.FAILED if jobid == 2 else RunJobStatus.COMPLETED,
            )
        )
    db.commit()
    return run


# The detail adds one aggregate count for the work summary beside the
# earliest-failed-job read; both are single-row whatever the job count.
@pytest.mark.parametrize(("suffix", "reads"), [("", 2), ("/jobs", 1)])
def test_detail_and_jobs_read_the_job_rows_once(
    app: FastAPI, db: Session, suffix: str, reads: int
) -> None:
    run = _run_with_job_rows(db)

    with captured_statements() as statements:
        res = TestClient(app).get(f"/runs/{run.id}{suffix}")

    assert res.status_code == 200
    assert len(statements.touching("run_jobs")) == reads


@pytest.mark.parametrize(
    ("method", "suffix"),
    [
        ("get", "/config"),
        ("get", "/config/deviations"),
        ("get", "/logs"),
    ],
)
def test_run_routes_that_need_no_job_rows_read_none(
    app: FastAPI, db: Session, method: str, suffix: str
) -> None:
    """Config 404s here (no snapshot), which is enough: the run is loaded first."""
    run = _run_with_job_rows(db)

    with captured_statements() as statements:
        TestClient(app).request(method.upper(), f"/runs/{run.id}{suffix}")

    assert statements.touching("run_jobs") == []


def test_user_without_backends_sees_an_empty_list(app: FastAPI, db: Session) -> None:
    authenticate_as(app, add_user(db))

    res = TestClient(app).get("/runs/backends")

    assert res.status_code == 200
    assert res.json() == []


def test_jobs_carry_workdir_relative_files_and_edges(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=1,
            rule="prepare",
            status=RunJobStatus.COMPLETED,
            inputs=["/etc/abs.csv", "../outside.csv", "./raw/in.csv"],
            outputs=["./results/b.nc", "results/a.nc", "/tmp/abs.out"],
        )
    )
    db.add(
        RunJob(
            run_id=run.id,
            snakemake_job_id=2,
            rule="solve",
            status=RunJobStatus.COMPLETED,
            inputs=["results/b.nc", "results/a.nc"],
            outputs=["results/solved.nc"],
        )
    )
    db.commit()

    res = TestClient(app).get(f"/runs/{run.id}/jobs")

    assert res.status_code == 200
    first, second = res.json()["jobs"]
    assert first["inputs"] == ["raw/in.csv"]
    assert first["outputs"] == ["results/b.nc", "results/a.nc"]
    assert first["upstream"] == []
    assert first["upstream_edges"] == []
    assert second["upstream"] == [1]
    assert second["upstream_edges"] == [
        {"job": 1, "path": "results/a.nc"},
        {"job": 1, "path": "results/b.nc"},
    ]


# ---------------------------------------------------------------------------
# Run work summary
# ---------------------------------------------------------------------------


def test_run_work_zero_job_success_is_up_to_date(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)

    work = TestClient(app).get(f"/runs/{run.id}").json()["work"]

    assert work == {"up_to_date": True, "jobs_computed": 0, "cache_hits": 0}


def test_run_work_counts_hits_and_computed_apart(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    for job_id, status, cache in [
        (1, RunJobStatus.COMPLETED, None),
        (2, RunJobStatus.COMPLETED, RunJobCache.STORED),
        (3, RunJobStatus.COMPLETED, RunJobCache.HIT),
        (4, RunJobStatus.RUNNING, None),
    ]:
        db.add(
            RunJob(
                run_id=run.id,
                snakemake_job_id=job_id,
                rule="r",
                status=status,
                cache=cache,
            )
        )
    db.commit()

    work = TestClient(app).get(f"/runs/{run.id}").json()["work"]

    assert work == {"up_to_date": False, "jobs_computed": 2, "cache_hits": 1}


def test_run_work_is_not_up_to_date_for_a_failed_run_without_jobs(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    run.status = RunStatus.FAILED
    db.commit()

    work = TestClient(app).get(f"/runs/{run.id}").json()["work"]

    assert work["up_to_date"] is False


def test_run_work_is_not_up_to_date_when_telemetry_is_missing(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    run = add_run(db, project)
    run.telemetry_missing = True
    db.commit()

    work = TestClient(app).get(f"/runs/{run.id}").json()["work"]

    assert work["up_to_date"] is False
