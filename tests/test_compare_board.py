"""A run's Compare board: its comparison ledger, the agent's `show_plots` on
it, and its seeding once a run has two solved scenarios."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.agent.board_parts import chart_ref_parts
from pypsa_app.backend.agent.network_tools import show_plots_impl
from pypsa_app.backend.agent.prompt import comparisons_text
from pypsa_app.backend.models import Run, RunStatus, Task
from pypsa_app.backend.schemas.boards import BoardScope, ShowPlotItem
from pypsa_app.backend.schemas.turn import ProjectDirInfo
from pypsa_app.backend.services.agent.figures.compare_seed import (
    SEEDED,
    seed_comparisons,
)
from pypsa_app.backend.services.agent.planned_run import (
    compare_members,
    project_comparisons,
    resolve_any_row,
    scope_ledger,
)
from pypsa_app.backend.services.charts.board import list_board
from pypsa_app.backend.services.charts.comparisons import COMPARE_PLOTS
from pypsa_app.backend.services.charts.ledger import LedgerRowNotFoundError
from pypsa_app.backend.services.networks.store import scan_project_networks
from pypsa_app.backend.tasks import figure_seed
from tests.helpers.agent import deps_for
from tests.helpers.networks import add_record_network, stamp_record
from tests.helpers.users import add_project, add_user
from tests.statistics.scenarios import sector_scenario

if TYPE_CHECKING:
    import pypsa
    from sqlalchemy.orm import Session

    from pypsa_app.backend.agent.deps import TurnDeps
    from pypsa_app.backend.models import Project, User

COST = "c02-system-cost-by-sector"


@pytest.fixture(scope="module")
def low() -> pypsa.Network:
    return sector_scenario(0)


@pytest.fixture(scope="module")
def high() -> pypsa.Network:
    return sector_scenario(300)


@pytest.fixture
def owner(engine_db: Session) -> User:
    return add_user(engine_db)


@pytest.fixture
def project(engine_db: Session, owner: User) -> Project:
    return add_project(engine_db, owner)


@pytest.fixture
def run(engine_db: Session, project: Project) -> Run:
    row = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="wf",
        status=RunStatus.COMPLETED,
    )
    engine_db.add(row)
    engine_db.commit()
    return row


@pytest.fixture
def paths(
    project: Project, run: Run, low: pypsa.Network, high: pypsa.Network
) -> list[str]:
    out = []
    for name, network in (("price-300", high), ("price-0", low)):
        rel = add_record_network(project, f"results/{name}/solved.record", network)
        stamp_record(project, rel, name=name, run_id=run.id)
        out.append(rel)
    return out


def _scope(run: Run) -> BoardScope:
    return BoardScope(kind="compare", id=str(run.id))


def test_members_are_the_solved_scenarios_by_name(
    engine_db: Session, project: Project, run: Run, paths: list[str]
) -> None:
    members = compare_members(engine_db, project, run)
    assert [m.name for m in members] == ["price-0", "price-300"]


def test_the_ledger_lists_every_comparison_by_run_row_id(
    engine_db: Session, project: Project, run: Run, paths: list[str]
) -> None:
    rows = scope_ledger(engine_db, project, _scope(run))
    assert [r.plot.slug for r in rows] == [p.slug for p in COMPARE_PLOTS]
    assert all(r.row_id == f"compare/{run.id}#{r.plot.slug}" for r in rows)
    assert all(r.plot.family == "compare" for r in rows)
    cost = next(r for r in rows if r.plot.slug == COST)
    assert cost.available
    assert cost.definition is not None
    assert cost.definition.networks == [paths[1], paths[0]]
    assert cost.version.startswith("compare:")
    row = resolve_any_row(engine_db, project, cost.row_id)
    assert row == cost
    with pytest.raises(LedgerRowNotFoundError):
        resolve_any_row(engine_db, project, f"compare/{run.id}#c99-nothing")


def test_one_scenario_has_nothing_to_compare(
    engine_db: Session, project: Project, run: Run, low: pypsa.Network
) -> None:
    rel = add_record_network(project, "results/one/solved.record", low)
    stamp_record(project, rel, name="one", run_id=run.id)
    assert compare_members(engine_db, project, run)[0].path == rel
    assert all(not r.available for r in scope_ledger(engine_db, project, _scope(run)))


def _deps(engine_db: Session, user: User, project: Project) -> TurnDeps:
    deps = deps_for(engine_db, user=user, project_row=project)
    deps.project = ProjectDirInfo(
        project_id=str(project.id),
        workflow_url="http://repo",
        workdir=f"/nonexistent/projects/{project.id}",
    )
    return deps


async def test_show_plots_puts_a_comparison_on_the_compare_board(
    engine_db: Session, owner: User, project: Project, run: Run, paths: list[str]
) -> None:
    deps = _deps(engine_db, owner, project)
    row_id = f"compare/{run.id}#{COST}"
    result = await show_plots_impl(deps, [ShowPlotItem(row_id=row_id)])
    assert "error" not in result, result
    (entry,) = result["entries"]
    assert entry["scope_kind"] == "compare"
    assert entry["scope_id"] == str(run.id)
    board = list_board(engine_db, project, _scope(run))
    assert [e.slug for e in board] == [COST]
    assert board[0].origin == "asked"
    # the chat card that opens the Compare section
    (part,) = chart_ref_parts(result)
    assert part.part.scope_kind == "compare"


async def test_a_comparison_adjusts_its_query_and_its_networks(
    engine_db: Session, owner: User, project: Project, run: Run, paths: list[str]
) -> None:
    deps = _deps(engine_db, owner, project)
    row_id = f"compare/{run.id}#{COST}"
    result = await show_plots_impl(
        deps,
        [
            ShowPlotItem(
                row_id=row_id,
                query={"metric": "capex"},
                networks=[paths[0], paths[1]],
            )
        ],
    )
    assert "error" not in result, result
    (entry,) = list_board(engine_db, project, _scope(run))
    assert entry.origin == "adjusted"
    assert entry.title.endswith(", adjusted")
    assert entry.definition["query"]["metric"] == "capex"
    assert entry.definition["networks"] == paths


async def test_other_networks_only_on_a_comparison(
    engine_db: Session, owner: User, project: Project, run: Run, paths: list[str]
) -> None:
    deps = _deps(engine_db, owner, project)
    result = await show_plots_impl(
        deps,
        [
            ShowPlotItem(
                row_id=f"{paths[0]}#02-annual-energy-flows", networks=list(paths)
            )
        ],
    )
    assert "only a comparison row" in result["error"]


def test_seeding_queues_once_and_puts_the_fixed_set_up(
    engine_db: Session, project: Project, run: Run, paths: list[str]
) -> None:
    entries = scan_project_networks(project, live=False).entries
    figure_seed.queue_due_seeds(engine_db, project, entries)
    kinds = [t.kind for t in engine_db.scalars(select(Task))]
    assert kinds.count("seed_comparisons") == 1
    figure_seed.queue_due_seeds(engine_db, project, entries)
    kinds = [t.kind for t in engine_db.scalars(select(Task))]
    assert kinds.count("seed_comparisons") == 1

    seeded = seed_comparisons(engine_db, project, run.id)
    slugs = [e.slug for e in seeded]
    assert slugs
    assert set(slugs) <= {*SEEDED, "c11-electricity-generation-mix"}
    assert {e.origin for e in seeded} == {"seeded"}
    # seeding again replaces, never duplicates
    again = seed_comparisons(engine_db, project, run.id)
    board = list_board(engine_db, project, _scope(run))
    assert len(board) == len(again) == len(seeded)


def test_a_record_followup_leaves_the_compare_seed_to_the_run(
    engine_db: Session, project: Project, run: Run, paths: list[str]
) -> None:
    from pypsa_app.backend.tasks import annotations

    entries = scan_project_networks(project, live=False).entries
    # one record at a time, as each conversion queues its own follow-ups: the
    # run's state is its members together, so no compare seed yet
    for entry in entries:
        figure_seed.queue_due_seeds(engine_db, project, [entry], compare=False)
    kinds = [t.kind for t in engine_db.scalars(select(Task))]
    assert kinds.count("seed_figures") == 2
    assert "seed_comparisons" not in kinds
    # the run's follow-up, once its outputs have all converted: one seeding,
    # keyed off every member, labelled with the run
    annotations.queue_run_followups(project, run.id)
    engine_db.expire_all()
    (task,) = [
        t for t in engine_db.scalars(select(Task)) if t.kind == "seed_comparisons"
    ]
    assert task.label == "Seed the Compare board of wf"
    assert task.payload == {"project_id": str(project.id), "run_id": str(run.id)}
    # the listing's catch-up with every entry lands on the same key
    assert figure_seed.queue_due_seeds(engine_db, project, entries) == 0
    annotations.queue_run_followups(project, run.id)
    engine_db.expire_all()
    kinds = [t.kind for t in engine_db.scalars(select(Task))]
    assert kinds.count("seed_comparisons") == 1


def test_the_landing_lists_the_run_comparisons(
    engine_db: Session, project: Project, run: Run, paths: list[str]
) -> None:
    (found,) = project_comparisons(engine_db, project)
    assert found.row_head == f"compare/{run.id}"
    assert found.networks[0].startswith("price-0")
    assert COST in found.plots
    text = "\n".join(comparisons_text([found]))
    assert f"head compare/{run.id}" in text
    assert "c02" in text
    assert "c02-system-cost-by-sector (stacked)" in text


def test_a_pathway_orders_its_networks_by_the_year_in_their_paths(
    engine_db: Session,
    project: Project,
    run: Run,
    low: pypsa.Network,
    high: pypsa.Network,
) -> None:
    for year, network in ((2040, high), (2030, low)):
        rel = add_record_network(project, f"results/p/solved_{year}.record", network)
        stamp_record(project, rel, name=f"solved_{year}", run_id=run.id)
    members = compare_members(engine_db, project, run)
    assert [m.name for m in members] == ["solved_2030", "solved_2040"]


def test_a_comparison_row_resolves_by_its_number(
    engine_db: Session, project: Project, run: Run, paths: list[str]
) -> None:
    row = resolve_any_row(engine_db, project, f"compare/{run.id}#c04")
    assert row.plot.slug == "c04-emissions-by-sector"
