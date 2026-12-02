"""The compare scope of the boards service: read, place, remove, restore."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.errors import ForbiddenError, NotFoundError, UnprocessableError
from pypsa_app.backend.models import BoardEntry, ProjectRole
from pypsa_app.backend.schemas.boards import PlaceDefinition, PlaceEntry
from pypsa_app.backend.schemas.charts import CompareChart, CompareQuery
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.boards.compare import run_members
from pypsa_app.backend.services.charts.compare_catalogue import compare_catalogue
from pypsa_app.backend.services.runs import control
from pypsa_app.backend.workdir.networks import network_record_dir
from tests.support.agent_monitors import add_run
from tests.support.networks import (
    example_network,
    solved,
    stamp_record,
    stamp_run_record,
)
from tests.support.users import add_project, admin_user, editor_access

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.boards import Board
    from pypsa_app.backend.services.access.policy import Access


class World:
    """A run with `count` solved member records, an editor and a viewer."""

    def __init__(self, db: Session, count: int = 3) -> None:
        self.db = db
        self.project: Project = add_project(db, admin_user(db))
        self.run = add_run(db, project=self.project, workflow="wf")
        self.run_id = str(self.run.id)
        self.editor: Access = editor_access(self.project)
        self.viewer: Access = editor_access(self.project, role=ProjectRole.VIEWER)
        for i in range(count):
            self.stamp(f"m{i}", run=True)

    def stamp(self, name: str, *, run: bool, done: bool = True) -> str:
        if run:
            return stamp_run_record(
                self.project, self.run, f"{name}.nc", name=name, done=done
            )
        rel = f"networks/{name}.record"
        n = example_network("ac_dc_meshed")
        stamp_record(
            self.project,
            rel,
            name=name,
            source_path=f"{name}.nc",
            network=solved(n) if done else n,
        )
        return rel

    def board(self, access: Access | None = None) -> Board:
        return boards.board(self.db, access or self.editor, "compare", self.run_id)

    def place(self, *items: PlaceDefinition | PlaceEntry) -> list[boards.PlacedEntry]:
        return boards.place_charts(
            self.db, self.editor, "compare", self.run_id, list(items), None
        )

    def members(self) -> list[str]:
        return [m.id for m in run_members(self.db, self.project, self.run)]

    def chart(self, networks: list[str], **kw: object) -> CompareChart:
        return CompareChart(
            source="compare",
            form="stacked",
            query=CompareQuery(metric="capex", by="carrier"),
            networks=networks,
            **kw,
        )

    def rows(self) -> list[BoardEntry]:
        self.db.expire_all()
        return list(self.db.scalars(select(BoardEntry)))


def test_the_catalogue_appears_in_order_with_skips_reasoned(db: Session) -> None:
    world = World(db)
    board = world.board()
    expected = compare_catalogue(run_members(db, world.project, world.run))
    drawn = [e.slug for e in expected if e.definition is not None]
    assert [f.slug for f in board.figures] == drawn
    assert [e.slug for e in board.skipped] == [
        e.slug for e in expected if e.skipped is not None
    ]
    assert all(e.skipped for e in board.skipped)
    assert (board.scope_kind, board.scope_id) == ("compare", world.run_id)


def test_a_placed_compare_definition_appends(db: Session) -> None:
    world = World(db)
    before = len(world.board().figures)
    [placed] = world.place(PlaceDefinition(definition=world.chart(world.members()[:2])))
    assert placed.existing is False
    figures = world.board().figures
    assert len(figures) == before + 1
    assert figures[-1].entry_id == placed.entry_id


def test_replace_by_slug_adjusts_a_catalogue_slot(db: Session) -> None:
    world = World(db)
    slot = next(f for f in world.board().figures if f.slug)
    assert slot.slug is not None
    [placed] = world.place(
        PlaceDefinition(
            definition=world.chart(world.members()[:2], fold=3), replace=slot.slug
        )
    )
    assert placed.entry_id == slot.slug
    assert placed.origin == "adjusted"


def test_a_network_outside_the_run_is_accepted(db: Session) -> None:
    world = World(db)
    outside = world.stamp("outside", run=False)
    [placed] = world.place(
        PlaceDefinition(definition=world.chart([world.members()[0], outside]))
    )
    assert placed.existing is False


def test_a_statistics_definition_is_a_422_that_writes_nothing(db: Session) -> None:
    world = World(db)
    stats = parse_statistics(world.members()[0])
    with pytest.raises(UnprocessableError, match="compare-source"):
        world.place(PlaceDefinition(definition=stats))
    assert world.rows() == []


def parse_statistics(network: str) -> object:
    from pypsa_app.backend.services.charts.definition import (
        parse_definition,
    )

    return parse_definition(
        {
            "source": "statistics",
            "query": {"metric": "capex"},
            "networks": [network],
        }
    )


def test_an_unsolved_network_is_a_422(db: Session) -> None:
    world = World(db)
    raw = world.stamp("raw", run=False, done=False)
    with pytest.raises(UnprocessableError, match="raw"):
        world.place(PlaceDefinition(definition=world.chart([world.members()[0], raw])))
    assert world.rows() == []


def test_a_missing_network_is_a_404(db: Session) -> None:
    world = World(db)
    with pytest.raises(NotFoundError):
        world.place(
            PlaceDefinition(
                definition=world.chart([world.members()[0], "networks/none.record"])
            )
        )


def test_a_viewer_reads_but_cannot_write(db: Session) -> None:
    world = World(db)
    assert world.board(world.viewer).figures
    chart = PlaceDefinition(definition=world.chart(world.members()[:2]))
    with pytest.raises(ForbiddenError):
        boards.place_charts(db, world.viewer, "compare", world.run_id, [chart], None)
    with pytest.raises(ForbiddenError):
        boards.remove_entry(db, world.viewer, "compare", world.run_id, "x")
    with pytest.raises(ForbiddenError):
        boards.restore_entry(db, world.viewer, "compare", world.run_id, "x")


def test_remove_and_restore_round_trip(db: Session) -> None:
    world = World(db)
    before = world.board()
    slot = next(f for f in before.figures if f.slug)
    removed = boards.remove_entry(
        db, world.editor, "compare", world.run_id, slot.entry_id
    )
    assert [h.slug for h in removed.hidden] == [slot.slug]
    assert slot.entry_id not in [f.entry_id for f in removed.figures]
    assert slot.slug is not None
    restored = boards.restore_entry(
        db, world.editor, "compare", world.run_id, slot.slug
    )
    assert restored.hidden == []
    assert [f.entry_id for f in restored.figures] == [
        f.entry_id for f in before.figures
    ]


def test_a_one_member_run_has_no_figures_and_eight_few_members_skips(
    db: Session,
) -> None:
    world = World(db, count=1)
    board = world.board()
    assert board.figures == []
    assert [e.skipped for e in board.skipped] == ["FEW_MEMBERS"] * 8


def test_the_version_changes_when_a_member_is_rewritten(db: Session) -> None:
    world = World(db)
    first = world.board().version
    assert world.board().version == first
    name = world.members()[0].removeprefix("networks/").removesuffix(".record")
    stamp_record(
        world.project,
        f"networks/{name}.record",
        name=name,
        run_id=world.run.id,
        source_path=f"{name}.nc",
        network=solved(example_network("ac_dc_meshed")),
    )
    assert network_record_dir(world.project, f"networks/{name}.record")
    assert world.board().version != first


def test_the_version_changes_when_a_member_joins_the_run(db: Session) -> None:
    world = World(db)
    first = world.board().version

    world.stamp("m9", run=True)

    assert world.board().version != first


def test_an_unknown_run_is_a_404(db: Session) -> None:
    world = World(db)
    with pytest.raises(NotFoundError):
        boards.board(db, world.editor, "compare", str(uuid.uuid4()))


def test_deleting_the_run_drops_its_compare_rows(db: Session) -> None:
    world = World(db)
    world.place(PlaceDefinition(definition=world.chart(world.members()[:2])))
    assert world.rows()
    control._remove_row(db, world.run)
    assert world.rows() == []
