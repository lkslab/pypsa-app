"""`show_plots`: the agent puts catalogue plots on a network's Results board."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest

from pypsa_app.backend.agent.network_tools import show_plots_impl
from pypsa_app.backend.models import ProjectRole
from pypsa_app.backend.schemas.boards import BoardScope, ShowPlotItem
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.charts.board import list_board
from pypsa_app.backend.services.charts.catalogue import UNSOLVED
from tests.helpers.agent import deps_for, tool_names
from tests.helpers.networks import (
    add_record_network,
    dispatch_network,
    solved,
    stamp_record,
)
from tests.helpers.users import add_member, add_project, add_user

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.agent.deps import TurnDeps
    from pypsa_app.backend.models import Project, User

SANKEY = "02-annual-energy-flows"
TREEMAP = "06-cost-treemap"


@pytest.fixture(scope="module")
def solved_network() -> object:
    return solved(dispatch_network())


@pytest.fixture
def owner(engine_db: Session) -> User:
    return add_user(engine_db)


@pytest.fixture
def project(engine_db: Session, owner: User) -> Project:
    return add_project(engine_db, owner)


@pytest.fixture
def path(project: Project, solved_network: object) -> str:
    rel = add_record_network(project, "networks/opt.record", solved_network)  # type: ignore[arg-type]
    stamp_record(project, rel, name="opt")
    return rel


def _deps(engine_db: Session, user: User, project: Project) -> TurnDeps:
    deps = deps_for(engine_db, user=user, project_row=project)
    deps.project = ProjectDirInfo(
        project_id=str(project.id),
        workflow_url="http://repo",
        workdir=f"/nonexistent/projects/{project.id}",
    )
    return deps


def _item(path: str, slug: str, **kw: object) -> ShowPlotItem:
    return ShowPlotItem(row_id=f"{path}#{slug}", **kw)  # type: ignore[arg-type]


async def test_show_plots_is_offered_once_the_turn_has_a_project(
    engine_db: Session, owner: User, project: Project
) -> None:
    deps = _deps(engine_db, owner, project)
    assert "show_plots" in await tool_names(deps)
    deps.project = None
    assert "show_plots" not in await tool_names(deps)


async def test_asked_plots_land_on_the_board_in_order(
    engine_db: Session, owner: User, project: Project, path: str
) -> None:
    deps = _deps(engine_db, owner, project)
    result = await show_plots_impl(deps, [_item(path, SANKEY), _item(path, TREEMAP)])

    assert "error" not in result, result
    assert result["project_id"] == str(project.id)
    titles = [e["title"] for e in result["entries"]]
    assert titles == ["Annual energy flows — opt", "System cost treemap — opt"]
    assert all(e["scope_id"] == path for e in result["entries"])
    board = list_board(engine_db, project, BoardScope(kind="network", id=path))
    assert [e.slug for e in board] == [SANKEY, TREEMAP]
    assert {e.origin for e in board} == {"asked"}
    assert {e.message_id for e in board} == {deps.message_id}
    assert [str(e.id) for e in board] == [e["entry_id"] for e in result["entries"]]


async def test_an_override_adjusts_the_entry_in_place(
    engine_db: Session, owner: User, project: Project, path: str
) -> None:
    deps = _deps(engine_db, owner, project)
    first = await show_plots_impl(deps, [_item(path, SANKEY), _item(path, TREEMAP)])
    sankey_id = first["entries"][0]["entry_id"]

    second = await show_plots_impl(
        deps,
        [
            _item(
                path,
                SANKEY,
                query={"threshold": 0.05},
                replace_entry_id=uuid.UUID(sankey_id),
            )
        ],
    )
    assert "error" not in second, second
    assert second["entries"][0]["title"].endswith(", adjusted")
    board = list_board(engine_db, project, BoardScope(kind="network", id=path))
    assert [e.position for e in board] == [0, 1]
    assert board[0].origin == "adjusted"
    assert str(board[0].id) == second["entries"][0]["entry_id"]
    assert board[0].definition["query"]["threshold"] == 0.05


async def test_an_unknown_row_is_an_error_naming_it(
    engine_db: Session, owner: User, project: Project, path: str
) -> None:
    deps = _deps(engine_db, owner, project)
    result = await show_plots_impl(deps, [_item(path, "99-no-such-plot")])
    assert "99-no-such-plot" in result["error"]
    assert list_board(engine_db, project, BoardScope(kind="network", id=path)) == []


async def test_an_undrawable_plot_names_the_reason(
    engine_db: Session, owner: User, project: Project
) -> None:
    rel = add_record_network(project, "networks/raw.record", dispatch_network())
    deps = _deps(engine_db, owner, project)
    result = await show_plots_impl(deps, [_item(rel, SANKEY)])
    assert UNSOLVED in result["error"]
    assert list_board(engine_db, project, BoardScope(kind="network", id=rel)) == []


async def test_a_viewer_is_refused(
    engine_db: Session, project: Project, path: str
) -> None:
    viewer = add_user(engine_db)
    add_member(engine_db, project, viewer, ProjectRole.VIEWER)
    deps = _deps(engine_db, viewer, project)
    result = await show_plots_impl(deps, [_item(path, SANKEY)])
    assert "error" in result
    assert list_board(engine_db, project, BoardScope(kind="network", id=path)) == []
