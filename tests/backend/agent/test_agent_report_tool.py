"""The reports tools: the model-facing descriptions, and their calls over a real DB."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.agent import effects
from pypsa_app.backend.agent.events import ref_parts
from pypsa_app.backend.agent.reports_tools import (
    create_report,
    edit_report,
    list_reports,
    read_report,
    save_report,
    toolset,
)
from pypsa_app.backend.models import Project, ProjectMember, ProjectRole, Report, User
from pypsa_app.backend.schemas.agent import ReportRefPart
from pypsa_app.backend.services.reports import document
from tests.support.agent import deps_for, run_context
from tests.support.settings import settings_override
from tests.support.users import add_project, add_user, editor_access

if TYPE_CHECKING:
    from pathlib import Path

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.report import ReportResponse


def _description() -> str:
    return toolset.tools["save_report"].description or ""


def test_description_teaches_the_python_cell_fence() -> None:
    description = _description()
    assert "```{python}" in description
    assert "```python" in description
    assert "never paste output" in description


def test_description_keeps_the_updated_at_token() -> None:
    assert "updated_at" in _description()


def test_save_report_has_no_name_parameter() -> None:
    props = toolset.tools["save_report"].function_schema.json_schema["properties"]
    assert "name" not in props


def test_edit_report_description_teaches_snippets() -> None:
    description = toolset.tools["edit_report"].description or ""
    assert "read_report" in description
    assert "unique" in description
    assert "token" in description
    assert "empty" in description


def test_cell_guidance_names_the_network_path_on_both_write_tools() -> None:
    for name in ("save_report", "edit_report"):
        description = toolset.tools[name].description or ""
        assert 'pypsa.Network("<path>")' in description
        assert "networks[" not in description


# The tools against a real DB, through a turn context.


@pytest.fixture
def project(engine_db: Session, tmp_path: Path) -> tuple[User, Project]:
    settings_override(mode="server", data_dir=str(tmp_path))
    user = add_user(engine_db)
    return user, add_project(engine_db, user)


def _report(
    db: Session, user: User, project: Project, name: str, markdown: str = ""
) -> ReportResponse:
    return document.create_report(db, editor_access(project, user), name, markdown)


def _ctx(db: Session, user: User, project: Project, **fields: object):
    return run_context(deps_for(db, user=user, project_row=project, **fields))


async def test_read_report_without_argument_reads_the_focused_report(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    _report(engine_db, user, proj, "Other", "other")
    focused = _report(engine_db, user, proj, "Mine", "# mine")

    result = await read_report(
        _ctx(engine_db, user, proj, focused_report_id=focused.id)
    )

    assert (result["slug"], result["markdown"]) == ("mine", "# mine")


async def test_read_report_with_none_focused_errors_with_the_candidates(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    _report(engine_db, user, proj, "Alpha")

    result = await read_report(_ctx(engine_db, user, proj))

    assert "report argument" in result["error"]
    assert "ask the user" in result["error"]
    assert result["reports"] == [{"slug": "alpha", "name": "Alpha"}]


async def test_a_slug_argument_reaches_a_report_that_is_not_focused(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    other = _report(engine_db, user, proj, "Other", "other")
    focused = _report(engine_db, user, proj, "Mine", "mine")

    result = await read_report(
        _ctx(engine_db, user, proj, focused_report_id=focused.id), report="other"
    )

    assert result["report_id"] == str(other.id)


async def test_a_renamed_report_is_still_reached_by_its_old_slug(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    created = _report(engine_db, user, proj, "Draft", "text")
    row = engine_db.get(Report, created.id)
    document.save_report(
        engine_db,
        editor_access(proj, user),
        row,
        expected=row.updated_at,
        name="Final",
        markdown=None,
    )

    result = await read_report(_ctx(engine_db, user, proj), report="draft")

    assert (result["slug"], result["name"]) == ("draft", "Final")


async def test_a_stale_slug_errors_with_the_candidates(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    _report(engine_db, user, proj, "Alpha")

    for tool, args in (
        (read_report, {}),
        (edit_report, {"old_string": "", "new_string": "x"}),
        (save_report, {"markdown": "x"}),
    ):
        result = await tool(_ctx(engine_db, user, proj), report="gone", **args)
        assert "gone" in result["error"]
        assert result["reports"] == [{"slug": "alpha", "name": "Alpha"}]


async def test_a_save_with_a_stale_token_returns_the_current_copy(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    created = _report(engine_db, user, proj, "Doc", "one")
    ctx = _ctx(engine_db, user, proj, focused_report_id=created.id)

    result = await save_report(ctx, markdown="two", updated_at="2000-01-01T00:00:00")

    assert result["error"]
    assert result["current"]["markdown"] == "one"


async def test_save_and_edit_write_the_focused_report(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    created = _report(engine_db, user, proj, "Doc", "body")
    ctx = _ctx(engine_db, user, proj, focused_report_id=created.id)

    read = await read_report(ctx)
    saved = await save_report(ctx, markdown="new body", updated_at=read["updated_at"])
    edited = await edit_report(ctx, old_string="new", new_string="newer")

    assert saved["slug"] == "doc"
    assert edited["markdown"] == "newer body"
    assert engine_db.query(Report).count() == 1


async def test_a_viewer_turn_reads_but_cannot_edit_or_save(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    owner, proj = project
    created = _report(engine_db, owner, proj, "Doc", "body")
    viewer = add_user(engine_db)
    proj.members.append(ProjectMember(user_id=viewer.id, role=ProjectRole.VIEWER))
    engine_db.commit()
    ctx = _ctx(engine_db, viewer, proj, focused_report_id=created.id)

    assert (await read_report(ctx))["markdown"] == "body"
    edited = await edit_report(ctx, old_string="body", new_string="x")
    saved = await save_report(ctx, markdown="x", updated_at="2000-01-01T00:00:00")
    assert "error" in edited
    assert "error" in saved
    engine_db.expire_all()
    assert engine_db.get(Report, created.id).markdown == "body"


async def test_no_findings_report_is_created_by_a_tool_call(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project

    await read_report(_ctx(engine_db, user, proj))
    await edit_report(_ctx(engine_db, user, proj), old_string="", new_string="x")

    assert engine_db.query(Report).count() == 0


async def test_list_reports_lists_the_projects_reports_with_first_heading(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project
    _report(engine_db, user, proj, "Old", "intro\n\n## Costs\n\n# Later")
    _report(engine_db, user, proj, "Bare", "no heading here")
    other = add_project(engine_db, user)
    _report(engine_db, user, other, "Elsewhere", "# Hidden")

    result = await list_reports(_ctx(engine_db, user, proj))

    assert [(r["slug"], r["heading"]) for r in result["reports"]] == [
        ("bare", None),
        ("old", "Costs"),
    ]
    assert {"slug", "name", "updated_at", "heading"} == set(result["reports"][0])


async def test_create_report_returns_slug_and_ref(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    user, proj = project

    result = await create_report(_ctx(engine_db, user, proj), name="Wind Study")

    report = engine_db.query(Report).one()
    assert result["slug"] == "wind-study"
    assert result["report_id"] == str(report.id)
    assert result["ref"] == f':report{{id="{report.id}"}}'
    assert report.markdown == ""
    parts = ref_parts(effects.of(toolset.tools["create_report"].tool_def), result)
    assert [p.part for p in parts] == [
        ReportRefPart(type="report-ref", report_id=report.id, name="Wind Study")
    ]


async def test_create_report_on_a_viewer_turn_is_refused(
    engine_db: Session, project: tuple[User, Project]
) -> None:
    _owner, proj = project
    viewer = add_user(engine_db)
    proj.members.append(ProjectMember(user_id=viewer.id, role=ProjectRole.VIEWER))
    engine_db.commit()

    result = await create_report(_ctx(engine_db, viewer, proj), name="Nope")

    assert "error" in result
    assert engine_db.query(Report).count() == 0
