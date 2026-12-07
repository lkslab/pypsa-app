"""Project routes: the /contents listing."""

from datetime import timedelta

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from pypsa_app.backend.models import (
    Project,
    Report,
    utcnow,
)
from pypsa_app.backend.schemas.charts import StatisticsChart
from pypsa_app.backend.schemas.directive import chart_directive
from tests.backend.api.routes.projects.helpers import add_report, add_run, add_session
from tests.support.users import (
    add_project,
    add_user,
    admin_user,
    authenticate_as,
)


def test_contents_lists_runs_reports_and_sessions(app: FastAPI, db: Session) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    other = add_project(db, owner, name="other")
    run = add_run(db, project, workflow="in-wf")
    report = add_report(db, project, name="in-rep")
    session = add_session(db, owner, project, name="in-sess")
    add_run(db, other, workflow="other-wf")

    res = TestClient(app).get(f"/projects/{project.id}/contents")

    assert res.status_code == 200
    body = res.json()
    assert "networks" not in body
    assert len(body["runs"]) == 1
    run_body = body["runs"][0]
    assert run_body["created_at"]
    assert {k: v for k, v in run_body.items() if k != "created_at"} == {
        "id": str(run.id),
        "workflow": "in-wf",
        "configfile": None,
        "status": "QUEUED",
    }
    assert len(body["reports"]) == 1
    report_body = body["reports"][0]
    assert report_body["created_at"]
    assert report_body["updated_at"]
    assert {
        k: v for k, v in report_body.items() if k not in {"created_at", "updated_at"}
    } == {
        "id": str(report.id),
        "name": "in-rep",
        "slug": report.slug,
        "network_paths": [],
    }
    assert [(x["id"], x["name"], x["project_id"]) for x in body["sessions"]] == [
        (str(session.id), "in-sess", str(project.id))
    ]
    assert "monitors" not in body["sessions"][0]


def test_contents_hides_other_users_sessions(app: FastAPI, db: Session) -> None:
    owner = add_user(db)
    viewer = add_user(db)
    project = add_project(db, owner, instance_visible=True)
    add_session(db, owner, project, name="private-chat")
    mine = add_session(db, viewer, project, name="my-chat")
    authenticate_as(app, viewer)

    res = TestClient(app).get(f"/projects/{project.id}/contents")

    assert res.status_code == 200
    assert [(x["id"], x["name"]) for x in res.json()["sessions"]] == [
        (str(mine.id), "my-chat")
    ]


def test_contents_counts_other_users_sessions_without_naming_them(
    app: FastAPI, db: Session
) -> None:
    owner = add_user(db)
    member = add_user(db)
    project = add_project(db, owner, instance_visible=True)
    add_session(db, owner, project, name="mine")
    add_session(db, member, project, name="theirs-1")
    add_session(db, member, project, name="theirs-2")
    authenticate_as(app, owner)

    body = TestClient(app).get(f"/projects/{project.id}/contents").json()

    assert [x["name"] for x in body["sessions"]] == ["mine"]
    assert body["other_session_count"] == 2


def test_contents_lists_runs_and_reports_newest_first(
    app: FastAPI, db: Session
) -> None:
    owner = admin_user(db)
    project = add_project(db, owner)
    older_run = add_run(db, project, workflow="older-wf")
    older_run.created_at = utcnow() - timedelta(minutes=10)
    older_report = add_report(db, project, name="older-rep")
    older_report.created_at = utcnow() - timedelta(minutes=10)
    db.commit()
    newer_run = add_run(db, project, workflow="newer-wf")
    newer_report = add_report(db, project, name="newer-rep")

    res = TestClient(app).get(f"/projects/{project.id}/contents")

    assert res.status_code == 200
    body = res.json()
    assert [entry["id"] for entry in body["runs"]] == [
        str(newer_run.id),
        str(older_run.id),
    ]
    assert [entry["id"] for entry in body["reports"]] == [
        str(newer_report.id),
        str(older_report.id),
    ]


def _chart(networks: list[str]) -> str:
    return chart_directive(
        StatisticsChart.model_validate(
            {
                "source": "statistics",
                "form": "bar",
                "query": {"metric": "optimal_capacity"},
                "networks": networks,
            }
        )
    )


def _report_with(db: Session, project: Project, body: str) -> Report:
    report = add_report(db, project)
    report.markdown = body
    db.commit()
    return report


def _contents(app: FastAPI, project: Project) -> dict:
    res = TestClient(app).get(f"/projects/{project.id}/contents")
    assert res.status_code == 200
    return res.json()


def _report_network_paths(app: FastAPI, project: Project, report: Report) -> list[str]:
    [entry] = [
        r for r in _contents(app, project)["reports"] if r["id"] == str(report.id)
    ]
    return entry["network_paths"]


def test_contents_report_lists_the_networks_of_its_charts(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    report = _report_with(
        db, project, _chart(["networks/b.record", "networks/a.record"]) + "\n"
    )

    assert _report_network_paths(app, project, report) == [
        "networks/b.record",
        "networks/a.record",
    ]


def test_contents_report_lists_inline_network_refs(app: FastAPI, db: Session) -> None:
    project = add_project(db, admin_user(db))
    report = _report_with(db, project, 'See :network{id="networks/a.record"} here.')

    assert _report_network_paths(app, project, report) == ["networks/a.record"]


def test_contents_report_unions_chart_and_inline_networks_without_duplicates(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    body = (
        f"{_chart(['a.record'])}\n\n"
        ':network{id="a.record"} and :network{id="b.record"} '
        ':network{id="b.record"}\n'
    )
    report = _report_with(db, project, body)

    assert _report_network_paths(app, project, report) == ["a.record", "b.record"]


def test_contents_report_skips_malformed_chart_directives(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    body = (
        "::chart{source=\"statistics\" networks='not json'}\n\n"
        '::chart{source="statistics" networks=\'{"a":1}\'}\n\n'
        '::chart{source="statistics"}\n\n'
        f"{_chart(['ok.record'])}\n"
    )
    report = _report_with(db, project, body)

    assert _report_network_paths(app, project, report) == ["ok.record"]


def test_contents_report_reads_paths_with_json_punctuation(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    path = "networks/it's, {odd}.record"
    report = _report_with(db, project, _chart([path]) + "\n")

    assert _report_network_paths(app, project, report) == [path]


def test_contents_report_keeps_refs_whose_record_is_gone(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    report = _report_with(db, project, ':network{id="gone.record"}')

    assert _report_network_paths(app, project, report) == ["gone.record"]


def test_contents_report_without_charts_or_refs_has_no_networks(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    report = _report_with(db, project, "just prose\n")

    assert _report_network_paths(app, project, report) == []


def test_contents_report_network_paths_follow_document_order(
    app: FastAPI, db: Session
) -> None:
    project = add_project(db, admin_user(db))
    body = f':network{{id="inline.record"}}\n\n{_chart(["figured.record"])}\n'
    report = _report_with(db, project, body)

    assert _report_network_paths(app, project, report) == [
        "inline.record",
        "figured.record",
    ]
