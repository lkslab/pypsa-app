"""A network's chart ledger and Results board over the API, and the board
service underneath (lkslab/pypsa-app#495)."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from fastapi.testclient import TestClient

from pypsa_app.backend.api.routes.boards import router
from pypsa_app.backend.kernel.workdir import read_report_file
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.schemas.boards import BoardScope
from pypsa_app.backend.services.charts.board import (
    BoardEntryNotFoundError,
    add_entries,
    board_slugs,
    fingerprint,
    item_from_row,
    list_board,
)
from pypsa_app.backend.services.charts.catalogue import UNSOLVED
from pypsa_app.backend.services.charts.ledger import resolve_row
from pypsa_app.backend.services.charts.spec import ChartRenderError
from pypsa_app.backend.services.reports.project_report import project_report
from tests.helpers.networks import (
    add_record_network,
    dispatch_network,
    solved,
    stamp_record,
)
from tests.helpers.users import add_member, add_project, add_user, authenticate_as

if TYPE_CHECKING:
    from fastapi import FastAPI
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project, User

SANKEY = "02-annual-energy-flows"
TREEMAP = "06-cost-treemap"
PRICES = "07-commodity-prices"


@pytest.fixture
def app(app_factory) -> FastAPI:  # type: ignore[no-untyped-def]
    return app_factory((router, "/projects"))


@pytest.fixture(scope="module")
def solved_network() -> object:
    return solved(dispatch_network())


@pytest.fixture
def owner(db: Session) -> User:
    return add_user(db)


@pytest.fixture
def project(db: Session, owner: User) -> Project:
    return add_project(db, owner)


@pytest.fixture
def path(project: Project, solved_network: object) -> str:
    rel = add_record_network(project, "networks/opt.record", solved_network)  # type: ignore[arg-type]
    stamp_record(project, rel, name="opt")
    return rel


def _client(app: FastAPI, user: User) -> TestClient:
    authenticate_as(app, user)
    return TestClient(app)


def _item(project: Project, path: str, slug: str, **kw: object):
    return item_from_row(project, resolve_row(project, f"{path}#{slug}"), **kw)  # type: ignore[arg-type]


# the ledger


def test_the_ledger_route_lists_every_plot(
    app: FastAPI, owner: User, project: Project, path: str
) -> None:
    r = _client(app, owner).get(
        f"/projects/{project.id}/ledger", params={"kind": "network", "id": path}
    )
    assert r.status_code == 200, r.text
    rows = r.json()
    assert len(rows) == 14
    by_slug = {row["plot"]["slug"]: row for row in rows}
    assert by_slug[SANKEY]["available"] is True
    assert by_slug[SANKEY]["row_id"] == f"{path}#{SANKEY}"
    assert by_slug["08-fuel-prices"]["available"] is False
    assert by_slug[SANKEY]["network"]["name"] == "opt"
    assert by_slug[SANKEY]["plot"]["role"].endswith(".")


def test_the_ledger_route_404s_an_unknown_network(
    app: FastAPI, owner: User, project: Project
) -> None:
    r = _client(app, owner).get(
        f"/projects/{project.id}/ledger",
        params={"kind": "network", "id": "networks/no.record"},
    )
    assert r.status_code == 404


# the board service


def test_an_unavailable_row_refuses_before_any_write(
    db: Session, project: Project
) -> None:
    rel = add_record_network(project, "networks/raw.record", dispatch_network())
    with pytest.raises(ChartRenderError, match=UNSOLVED):
        _item(project, rel, SANKEY)
    assert list_board(db, project, BoardScope(kind="network", id=rel)) == []


def test_entries_land_in_order_and_never_twice(
    db: Session, project: Project, path: str
) -> None:
    first = add_entries(
        db, project, [_item(project, path, SANKEY)], origin="asked", message_id=None
    )
    second = add_entries(
        db,
        project,
        [_item(project, path, TREEMAP), _item(project, path, SANKEY)],
        origin="ranked",
        message_id=None,
    )
    board = list_board(db, project, BoardScope(kind="network", id=path))
    assert [e.slug for e in board] == [SANKEY, TREEMAP]
    assert [e.position for e in board] == [0, 1]
    assert second[1].id == first[0].id
    assert board[0].origin == "asked"
    assert board[0].title == "Annual energy flows — opt"
    assert board[0].gist.endswith(".")
    assert board[0].fingerprint == fingerprint(_item(project, path, SANKEY).definition)
    current, older = board_slugs(
        db, project, BoardScope(kind="network", id=path), board[0].version_drawn
    )
    assert current == {SANKEY, TREEMAP}
    assert older == set()


def test_an_adjusted_chart_replaces_its_entry_in_place(
    db: Session, project: Project, path: str
) -> None:
    sankey, treemap = add_entries(
        db,
        project,
        [_item(project, path, SANKEY), _item(project, path, TREEMAP)],
        origin="asked",
        message_id=None,
    )
    adjusted = _item(
        project, path, SANKEY, query={"threshold": 0.05}, replace_entry_id=sankey.id
    )
    assert adjusted.title.endswith(", adjusted")
    assert adjusted.definition.query["threshold"] == 0.05

    (new,) = add_entries(db, project, [adjusted], origin="adjusted", message_id=None)
    board = list_board(db, project, BoardScope(kind="network", id=path))
    assert [e.id for e in board] == [new.id, treemap.id]
    assert new.position == 0
    assert new.fingerprint != sankey.fingerprint


def test_a_bad_override_refuses(db: Session, project: Project, path: str) -> None:
    with pytest.raises(ChartRenderError):
        _item(project, path, PRICES, query={"metric": "no-such-metric"})
    assert list_board(db, project, BoardScope(kind="network", id=path)) == []


# the board routes


def test_the_board_route_reads_in_order(
    app: FastAPI, db: Session, owner: User, project: Project, path: str
) -> None:
    client = _client(app, owner)
    empty = client.get(
        f"/projects/{project.id}/board", params={"kind": "network", "id": path}
    )
    assert empty.status_code == 200, empty.text
    assert empty.json() == []

    add_entries(
        db,
        project,
        [_item(project, path, TREEMAP), _item(project, path, SANKEY)],
        origin="seeded",
        message_id=None,
    )
    r = client.get(
        f"/projects/{project.id}/board", params={"kind": "network", "id": path}
    )
    body = r.json()
    assert [e["slug"] for e in body] == [TREEMAP, SANKEY]
    assert body[0]["directive"].startswith("::chart{source=")
    assert body[0]["origin"] == "seeded"
    assert body[0]["sent_to_report_at"] is None
    assert body[0]["definition"]["networks"] == [path]


def test_send_to_report_appends_once_and_stamps(
    app: FastAPI, db: Session, owner: User, project: Project, path: str
) -> None:
    (entry,) = add_entries(
        db, project, [_item(project, path, SANKEY)], origin="asked", message_id=None
    )
    client = _client(app, owner)
    assert project_report(db, project) is None

    r = client.post(f"/projects/{project.id}/boards/{entry.id}/report")
    assert r.status_code == 200, r.text
    report_id = uuid.UUID(r.json()["report_id"])
    body = read_report_file(project, report_id)
    assert body.startswith("### Annual energy flows — opt\n\n")
    assert body.count("::chart{") == 1
    # the heading is the title: the chart's frame draws none under it
    assert body.rstrip().endswith(' title=""}')

    again = client.post(f"/projects/{project.id}/boards/{entry.id}/report")
    assert again.status_code == 200
    assert uuid.UUID(again.json()["report_id"]) == report_id
    assert read_report_file(project, report_id).count("::chart{") == 1
    shown = client.get(
        f"/projects/{project.id}/board", params={"kind": "network", "id": path}
    )
    assert shown.json()[0]["sent_to_report_at"] is not None


def test_delete_takes_the_entry_off_the_board(
    app: FastAPI, db: Session, owner: User, project: Project, path: str
) -> None:
    (entry,) = add_entries(
        db, project, [_item(project, path, SANKEY)], origin="asked", message_id=None
    )
    client = _client(app, owner)
    r = client.delete(f"/projects/{project.id}/boards/{entry.id}")
    assert r.status_code == 200, r.text
    assert (
        client.get(
            f"/projects/{project.id}/board", params={"kind": "network", "id": path}
        ).json()
        == []
    )
    assert client.delete(f"/projects/{project.id}/boards/{entry.id}").status_code == 404


def test_a_viewer_reads_but_never_writes(
    app: FastAPI, db: Session, project: Project, path: str
) -> None:
    (entry,) = add_entries(
        db, project, [_item(project, path, SANKEY)], origin="asked", message_id=None
    )
    viewer = add_user(db)
    add_member(db, project, viewer, ProjectRole.VIEWER)
    client = _client(app, viewer)
    assert (
        client.get(
            f"/projects/{project.id}/board", params={"kind": "network", "id": path}
        ).status_code
        == 200
    )
    assert (
        client.post(f"/projects/{project.id}/boards/{entry.id}/report").status_code
        == 403
    )
    assert client.delete(f"/projects/{project.id}/boards/{entry.id}").status_code == 403


def test_another_projects_entry_is_not_found(
    app: FastAPI, db: Session, owner: User, project: Project, path: str
) -> None:
    (entry,) = add_entries(
        db, project, [_item(project, path, SANKEY)], origin="asked", message_id=None
    )
    other = add_project(db, owner)
    client = _client(app, owner)
    assert (
        client.post(f"/projects/{other.id}/boards/{entry.id}/report").status_code == 404
    )
    assert client.delete(f"/projects/{other.id}/boards/{entry.id}").status_code == 404
    with pytest.raises(BoardEntryNotFoundError):
        add_entries(
            db,
            project,
            [_item(project, path, TREEMAP, replace_entry_id=uuid.uuid4())],
            origin="adjusted",
            message_id=None,
        )


async def test_seen_notes_an_outcome_only_for_a_ranked_chart(
    app: FastAPI, db: Session, owner: User, project: Project, path: str
) -> None:
    from pypsa_app.backend.models import FigureDecision
    from pypsa_app.backend.services.agent.figures.rank import (
        RankRequest,
        rank_and_commit,
    )

    (asked,) = add_entries(
        db, project, [_item(project, path, PRICES)], origin="asked", message_id=None
    )
    committed = await rank_and_commit(
        RankRequest(project_id=project.id, mode="seed", networks=(path,))
    )
    ranked = next(e for e in committed.entries if e.id != asked.id)
    client = _client(app, owner)

    plain = client.post(
        f"/projects/{project.id}/boards/{asked.id}/seen", json={"kind": "viewed"}
    )
    assert plain.status_code == 200, plain.text
    assert plain.json()["message"] == "not a ranked chart"

    noted = client.post(
        f"/projects/{project.id}/boards/{ranked.id}/seen",
        json={"kind": "opened_from_chat"},
    )
    assert noted.json()["message"] == "noted"
    decision = db.get(FigureDecision, committed.decision_id)
    assert decision is not None
    assert "opened_from_chat" in decision.outcome[str(ranked.id)]
    bad = client.post(
        f"/projects/{project.id}/boards/{ranked.id}/seen", json={"kind": "liked"}
    )
    assert bad.status_code == 422
