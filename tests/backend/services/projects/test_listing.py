"""Project listing: the member page and the admin page."""

import uuid

import pytest
from sqlalchemy.orm import Session

from pypsa_app.backend.models import AgentSession, Report, Run
from pypsa_app.backend.schemas.common import FilteredListParams
from pypsa_app.backend.services.projects.listing import (
    list_all_projects_page,
    list_projects_page,
)
from tests.support.settings import settings_override
from tests.support.users import add_member, add_project, add_user, admin_user

PAGE = FilteredListParams(sort_by="name", sort_dir="asc")


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    return {"mode": "server"}


def test_member_page_shows_memberships_and_instance_visible_projects(
    db: Session,
) -> None:
    me = add_user(db)
    other = add_user(db)
    add_member(db, add_project(db, other, name="a-member"), me)
    add_project(db, other, name="b-visible", instance_visible=True)
    add_project(db, other, name="c-hidden")
    settings_override(sharing_instance_visible_enabled=True)

    page = list_projects_page(db, me, PAGE)

    assert [p.name for p in page.data] == ["a-member", "b-visible"]
    assert page.meta.total == 2
    assert page.data[1].effective_role == "viewer"


def test_member_page_hides_instance_visible_projects_when_sharing_is_off(
    db: Session,
) -> None:
    me = add_user(db)
    other = add_user(db)
    add_member(db, add_project(db, other, name="a-member"), me)
    add_project(db, other, name="b-visible", instance_visible=True)
    settings_override(sharing_instance_visible_enabled=False)

    page = list_projects_page(db, me, PAGE)

    assert [p.name for p in page.data] == ["a-member"]


def test_member_page_paginates(db: Session) -> None:
    me = add_user(db)
    add_project(db, me, name="alpha")
    add_project(db, me, name="beta")

    page = list_projects_page(db, me, FilteredListParams(limit=1, sort_by="name"))

    assert page.meta.total == 2
    assert page.meta.count == 1


def test_admin_page_counts_members_runs_reports_and_sessions(
    db: Session,
) -> None:
    owner = add_user(db)
    project = add_project(db, owner, name="busy")
    add_member(db, project, add_user(db))
    add_project(db, owner, name="empty")
    db.add_all(
        [
            Run(id=uuid.uuid4(), project_id=project.id, workflow="wf"),
            Run(id=uuid.uuid4(), project_id=project.id, workflow="wf"),
            Report(project_id=project.id, name="r", slug="r"),
            AgentSession(project_id=project.id, user_id=owner.id),
        ]
    )
    db.commit()

    page = list_all_projects_page(db, PAGE)

    busy, empty = page.data
    assert (busy.name, empty.name) == ("busy", "empty")
    assert (busy.member_count, busy.run_count) == (2, 2)
    assert (busy.report_count, busy.session_count) == (1, 1)
    assert [o.id for o in busy.owners] == [owner.id]
    assert (empty.member_count, empty.run_count) == (1, 0)
    assert admin_user(db).id not in [o.id for o in busy.owners]
