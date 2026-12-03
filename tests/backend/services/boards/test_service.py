"""The boards service over a real record: read, place, remove, restore."""

from __future__ import annotations

import asyncio
import os
import shutil
import uuid
from typing import TYPE_CHECKING

import pytest
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select

from pypsa_app.backend.errors import ForbiddenError, NotFoundError, UnprocessableError
from pypsa_app.backend.models import BoardEntry, ProjectRole, Run, RunStatus
from pypsa_app.backend.schemas.boards import (
    AddEntry,
    PlaceDefinition,
    PlaceEntry,
    PlaceItem,
)
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.boards.merge import fingerprint
from pypsa_app.backend.services.charts.bind import bind, materialize
from pypsa_app.backend.services.charts.catalogue import ENTRIES
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.workdir.paths import project_dir
from tests.support.door import add_live_run, index_remote
from tests.support.networks import (
    add_project_record,
    add_record_network,
    example_network,
    solved,
    stamp_record,
)
from tests.support.users import add_project, admin_user, editor_access
from tests.support.workdir import put_file

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Project
    from pypsa_app.backend.schemas.boards import Board, BoardFigure
    from pypsa_app.backend.schemas.charts import ChartDefinition
    from pypsa_app.backend.services.access.policy import Access
    from tests.support.fakes.compute import FakeComputeBackend
    from tests.support.networks import RecordedNetwork


class Scope:
    """A solved record with an editor and a viewer on its project."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.record: RecordedNetwork = add_project_record(
            db, admin_user(db), solved(example_network("ac_dc_meshed"))
        )
        assert self.record.project is not None
        self.editor: Access = editor_access(self.record.project)
        self.viewer: Access = editor_access(
            self.record.project, role=ProjectRole.VIEWER
        )
        self.path = self.record.path

    def board(self) -> Board:
        return boards.board(self.db, self.editor, "network", self.path)

    def figure(self, entry_id: str) -> BoardFigure:
        return next(f for f in self.board().figures if f.entry_id == entry_id)

    def place(self, *items: PlaceItem) -> list[boards.PlacedEntry]:
        return boards.place_charts(
            self.db, self.editor, "network", self.path, list(items), None
        )

    def new_row_for_test(self, definition: ChartDefinition) -> uuid.UUID:
        row = BoardEntry(
            project_id=self.editor.project.id,
            scope_kind="network",
            scope_id=self.path,
            position=0,
            slug="gone",
            origin="adjusted",
            definition=definition.model_dump(mode="json"),
            fingerprint=fingerprint(definition),
        )
        self.db.add(row)
        self.db.commit()
        return row.id

    def rows(self) -> list[BoardEntry]:
        self.db.expire_all()
        return list(self.db.scalars(select(BoardEntry).order_by(BoardEntry.position)))


@pytest.fixture
def scope(db: Session) -> Scope:
    return Scope(db)


def fold(figure: BoardFigure) -> int | None:
    fold: int | None = figure.definition.model_dump()["fold"]
    return fold


def variant(scope: Scope, slug: str = "balance-week", fold: int = 3) -> ChartDefinition:
    return scope.figure(slug).definition.model_copy(update={"fold": fold})


def test_a_catalogue_only_board_comes_back_in_catalogue_order(scope: Scope) -> None:
    board = scope.board()

    slugs = [f.slug for f in board.figures]
    order = [e.slug for e in ENTRIES]
    assert slugs == [s for s in order if s in slugs]
    assert slugs
    assert all(f.origin == "catalogue" for f in board.figures)
    assert board.hidden == []
    assert board.name
    assert scope.rows() == []


def test_the_network_board_version_follows_its_record(scope: Scope) -> None:
    before = scope.board().version
    assert scope.board().version == before

    stamp_record(
        scope.editor.project,
        scope.path,
        name="rewritten",
        network=solved(example_network("ac_dc_meshed")),
    )

    assert scope.board().version != before


def test_a_placed_entry_whose_network_was_deleted_still_reads(
    scope: Scope, db: Session
) -> None:
    other = "networks/other.record"
    stamp_record(
        scope.editor.project,
        other,
        name="other",
        network=solved(example_network("ac_dc_meshed")),
    )
    scope.place(PlaceDefinition(definition=variant(scope)))
    row = scope.rows()[0]
    row.definition = {**row.definition, "networks": [other]}
    db.commit()
    before = scope.board().version
    shutil.rmtree(project_dir(scope.editor.project) / other)

    after = scope.board()

    assert after.version != before


def test_skipped_entries_list_unsolved_first(db: Session) -> None:
    record = add_project_record(db, admin_user(db), example_network("ac_dc_meshed"))
    assert record.project is not None

    board = boards.board(db, editor_access(record.project), "network", record.path)

    assert board.skipped
    assert board.skipped[0].skipped == "UNSOLVED"


def test_an_unknown_network_is_a_404(scope: Scope) -> None:
    with pytest.raises(NotFoundError):
        boards.board(scope.db, scope.editor, "network", "nope.record")


def test_a_placement_appends(scope: Scope) -> None:
    before = len(scope.board().figures)

    [placed] = scope.place(PlaceDefinition(definition=variant(scope), caption="why"))

    assert placed.origin == "asked"
    assert placed.existing is False
    assert placed.gist == "why"
    figures = scope.board().figures
    assert len(figures) == before + 1
    assert figures[-1].entry_id == placed.entry_id


def test_placing_a_catalogue_definition_is_a_no_op(scope: Scope) -> None:
    figure = scope.figure("balance-week")

    [placed] = scope.place(PlaceDefinition(definition=figure.definition))

    assert placed.existing is True
    assert placed.entry_id == "balance-week"
    assert placed.origin == "catalogue"
    assert scope.rows() == []


def test_replacing_a_slug_adjusts_that_slot_in_place(scope: Scope) -> None:
    slugs = [f.slug for f in scope.board().figures]
    original = scope.figure("balance-week").definition

    [placed] = scope.place(
        PlaceDefinition(definition=variant(scope), replace="balance-week")
    )

    assert placed.entry_id == "balance-week"
    assert placed.origin == "adjusted"
    assert [f.slug for f in scope.board().figures] == slugs
    assert fold(scope.figure("balance-week")) == 3

    scope.place(PlaceDefinition(definition=original, replace="balance-week"))
    assert scope.rows() == []


def test_replacing_a_row_keeps_its_position(scope: Scope) -> None:
    [first, second] = scope.place(
        PlaceDefinition(definition=variant(scope, fold=3)),
        PlaceDefinition(definition=variant(scope, fold=4)),
    )
    ids = [f.entry_id for f in scope.board().figures]

    [placed] = scope.place(
        PlaceDefinition(definition=variant(scope, fold=5), replace=first.entry_id)
    )

    assert placed.entry_id == first.entry_id
    assert placed.origin == "adjusted"
    assert [f.entry_id for f in scope.board().figures] == ids
    assert second.entry_id in ids
    assert fold(scope.figure(first.entry_id)) == 5


def test_remove_hides_a_slot_and_deletes_an_appended_row(scope: Scope) -> None:
    [placed] = scope.place(PlaceDefinition(definition=variant(scope)))

    board = boards.remove_entry(
        scope.db, scope.editor, "network", scope.path, "emissions"
    )
    assert "emissions" not in [f.entry_id for f in board.figures]
    assert [h.slug for h in board.hidden] == ["emissions"]

    board = boards.remove_entry(
        scope.db, scope.editor, "network", scope.path, placed.entry_id
    )
    assert placed.entry_id not in [f.entry_id for f in board.figures]
    assert [r.slug for r in scope.rows()] == ["emissions"]

    with pytest.raises(NotFoundError):
        boards.remove_entry(scope.db, scope.editor, "network", scope.path, "nope")


def test_removing_an_adjusted_slot_hides_it(scope: Scope) -> None:
    scope.place(PlaceDefinition(definition=variant(scope), replace="balance-week"))

    board = boards.remove_entry(
        scope.db, scope.editor, "network", scope.path, "balance-week"
    )

    assert [h.slug for h in board.hidden] == ["balance-week"]
    [row] = scope.rows()
    assert row.definition is None
    assert row.fingerprint is None


def test_restore_unhides(scope: Scope) -> None:
    boards.remove_entry(scope.db, scope.editor, "network", scope.path, "emissions")

    board = boards.restore_entry(
        scope.db, scope.editor, "network", scope.path, "emissions"
    )

    assert board.hidden == []
    assert "emissions" in [f.entry_id for f in board.figures]
    with pytest.raises(NotFoundError):
        boards.restore_entry(scope.db, scope.editor, "network", scope.path, "emissions")


def test_placing_a_hidden_entrys_definition_unhides_it(scope: Scope) -> None:
    figure = scope.figure("emissions")
    boards.remove_entry(scope.db, scope.editor, "network", scope.path, "emissions")

    [placed] = scope.place(PlaceDefinition(definition=figure.definition))

    assert placed.existing is True
    assert placed.entry_id == "emissions"
    assert scope.board().hidden == []
    assert scope.rows() == []


def test_placing_a_stale_slug_overrides_fingerprint_keeps_the_override(
    scope: Scope,
) -> None:
    definition = variant(scope)
    stale = scope.new_row_for_test(definition)

    scope.place(PlaceDefinition(definition=definition))

    kept = next(r for r in scope.rows() if r.id == stale)
    assert kept.slug == "gone"
    assert kept.definition is not None
    assert kept.fingerprint is None


def test_a_bad_item_among_good_ones_writes_nothing(scope: Scope) -> None:
    good = PlaceDefinition(definition=variant(scope))
    elsewhere = PlaceDefinition(
        definition=variant(scope).model_copy(update={"networks": ["other.record"]})
    )
    unknown = PlaceDefinition(definition=variant(scope, fold=4), replace="nope")

    for bad in (elsewhere, unknown):
        with pytest.raises((UnprocessableError, NotFoundError)):
            scope.place(good, bad)
        assert scope.rows() == []


def test_placing_a_file_bound_chart_is_a_422(scope: Scope) -> None:
    item = PlaceDefinition(
        definition=parse_definition(
            {"source": "grid", "query": {}, "files": ["cutouts/wind.nc"]}
        )
    )

    with pytest.raises(UnprocessableError, match="run="):
        scope.place(PlaceDefinition(definition=variant(scope)), item)

    assert scope.rows() == []


def test_a_viewer_gets_403_on_every_write(scope: Scope) -> None:
    item = PlaceDefinition(definition=variant(scope))
    calls = [
        lambda: boards.place_charts(
            scope.db, scope.viewer, "network", scope.path, [item], None
        ),
        lambda: boards.remove_entry(
            scope.db, scope.viewer, "network", scope.path, "emissions"
        ),
        lambda: boards.restore_entry(
            scope.db, scope.viewer, "network", scope.path, "emissions"
        ),
    ]
    for call in calls:
        with pytest.raises(ForbiddenError):
            call()
    assert scope.rows() == []


class RunScope:
    """A finished run on a project with small input files in its workdir."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self.project = add_project(db, admin_user(db))
        self.editor: Access = editor_access(self.project)
        self.viewer: Access = editor_access(self.project, role=ProjectRole.VIEWER)
        run = Run(
            id=uuid.uuid4(),
            project_id=self.project.id,
            workflow="wf",
            configfile="config/test.yaml",
            status=RunStatus.COMPLETED,
        )
        db.add(run)
        db.commit()
        self.run_id = str(run.id)

    def board(self, access: Access | None = None, run_id: str | None = None) -> Board:
        return boards.board(
            self.db, access or self.editor, "run", run_id or self.run_id
        )

    def place(self, *items: PlaceItem) -> list[boards.PlacedEntry]:
        return boards.place_charts(
            self.db, self.editor, "run", self.run_id, list(items), None
        )

    def rows(self) -> list[BoardEntry]:
        self.db.expire_all()
        return list(self.db.scalars(select(BoardEntry).order_by(BoardEntry.position)))


@pytest.fixture
def run_scope(db: Session) -> RunScope:
    return RunScope(db)


def grid(path: str = "data/buses.csv") -> ChartDefinition:
    return parse_definition({"source": "grid", "query": {}, "files": [path]})


def test_an_empty_run_board(run_scope: RunScope) -> None:
    board = run_scope.board()

    assert (board.scope_kind, board.scope_id) == ("run", run_scope.run_id)
    assert board.name == "config/test.yaml"
    assert board.figures == []
    assert board.hidden == []
    assert board.skipped == []


def test_a_run_placement_appends_in_position_order(run_scope: RunScope) -> None:
    put_file(run_scope.project, "data/a.csv")
    put_file(run_scope.project, "data/b.csv")

    run_scope.place(PlaceDefinition(definition=grid("data/a.csv")))
    run_scope.place(PlaceDefinition(definition=grid("data/b.csv")))

    figures = run_scope.board().figures
    assert [f.definition.model_dump()["files"] for f in figures] == [
        ["data/a.csv"],
        ["data/b.csv"],
    ]
    assert {f.origin for f in figures} == {"asked"}


def test_a_network_bound_item_on_a_run_is_refused_with_nothing_written(
    run_scope: RunScope, scope: Scope
) -> None:
    put_file(run_scope.project, "data/a.csv")
    network_item = PlaceDefinition(definition=variant(scope))

    with pytest.raises(UnprocessableError, match="file-bound"):
        run_scope.place(PlaceDefinition(definition=grid("data/a.csv")), network_item)

    assert run_scope.rows() == []


def test_a_file_bound_item_on_a_network_is_refused_pointing_at_run(
    scope: Scope,
) -> None:
    item = PlaceDefinition(definition=grid())

    with pytest.raises(UnprocessableError, match="run="):
        scope.place(PlaceDefinition(definition=variant(scope)), item)

    assert scope.rows() == []


def test_a_missing_file_is_a_404_naming_item_and_path_and_writes_nothing(
    run_scope: RunScope,
) -> None:
    put_file(run_scope.project, "data/a.csv")

    with pytest.raises(NotFoundError, match=r"Item 1.*data/none\.csv"):
        run_scope.place(
            PlaceDefinition(definition=grid("data/a.csv")),
            PlaceDefinition(definition=grid("data/none.csv")),
        )

    assert run_scope.rows() == []


def test_a_file_a_live_run_may_still_write_is_accepted(run_scope: RunScope) -> None:
    add_live_run(run_scope.db, run_scope.project)

    run_scope.place(PlaceDefinition(definition=grid("far/x.nc")))

    assert len(run_scope.board().figures) == 1


def test_replacing_by_row_id_keeps_the_position(run_scope: RunScope) -> None:
    for name in ("a", "b"):
        put_file(run_scope.project, f"data/{name}.csv")
        run_scope.place(PlaceDefinition(definition=grid(f"data/{name}.csv")))
    first = run_scope.board().figures[0]
    put_file(run_scope.project, "data/c.csv")

    run_scope.place(
        PlaceDefinition(definition=grid("data/c.csv"), replace=first.entry_id)
    )

    figures = run_scope.board().figures
    assert [f.definition.model_dump()["files"] for f in figures] == [
        ["data/c.csv"],
        ["data/b.csv"],
    ]
    assert figures[0].entry_id == first.entry_id
    assert figures[0].origin == "adjusted"


def test_remove_deletes_the_row_and_restore_is_a_404(run_scope: RunScope) -> None:
    put_file(run_scope.project, "data/a.csv")
    [placed] = run_scope.place(PlaceDefinition(definition=grid("data/a.csv")))

    after = boards.remove_entry(
        run_scope.db, run_scope.editor, "run", run_scope.run_id, placed.entry_id
    )

    assert after.figures == []
    assert run_scope.rows() == []
    with pytest.raises(NotFoundError):
        boards.restore_entry(
            run_scope.db, run_scope.editor, "run", run_scope.run_id, "anything"
        )


def test_the_run_version_follows_a_bound_file_bytes(run_scope: RunScope) -> None:
    path = put_file(run_scope.project, "data/a.csv", b"one")
    run_scope.place(PlaceDefinition(definition=grid("data/a.csv")))
    before = run_scope.board().version
    assert run_scope.board().version == before

    os.utime(path, ns=(1, 1))
    same_bytes = run_scope.board().version
    path.write_bytes(b"three")
    after = run_scope.board().version

    assert same_bytes == before
    assert after != before


def test_the_run_version_changes_when_a_remote_file_arrives(
    door: tuple[Session, Project, FakeComputeBackend],
) -> None:
    db, project, fake = door
    run = Run(
        id=uuid.uuid4(),
        project_id=project.id,
        workflow="wf",
        status=RunStatus.COMPLETED,
    )
    db.add(run)
    db.commit()
    editor = editor_access(project)
    asyncio.run(index_remote(db, project, fake, {"far.nc": b"x" * 9}))
    boards.place_charts(
        db,
        editor,
        "run",
        str(run.id),
        [PlaceDefinition(definition=grid("far.nc"))],
        None,
    )
    before = boards.board(db, editor, "run", str(run.id)).version

    definition = grid("far.nc")
    asyncio.run(materialize(db, project, bind(db, project, definition)))

    assert boards.board(db, editor, "run", str(run.id)).version != before


def test_a_run_the_project_does_not_have_is_a_404(
    run_scope: RunScope, db: Session
) -> None:
    other = RunScope(db)

    with pytest.raises(NotFoundError):
        run_scope.board(run_id=other.run_id)
    with pytest.raises(NotFoundError):
        run_scope.board(run_id="not-a-uuid")


def test_a_viewer_reads_a_run_board_but_cannot_write(run_scope: RunScope) -> None:
    run_scope.board(run_scope.viewer)

    with pytest.raises(ForbiddenError):
        boards.place_charts(
            run_scope.db,
            run_scope.viewer,
            "run",
            run_scope.run_id,
            [PlaceDefinition(definition=grid())],
            None,
        )


def test_pointing_at_a_slug_returns_the_existing_figure(scope: Scope) -> None:
    [placed] = scope.place(PlaceEntry(entry="balance-week"))

    assert placed.existing is True
    assert placed.entry_id == "balance-week"
    assert placed.origin == "catalogue"
    assert scope.rows() == []


def test_pointing_at_a_placed_row_id_returns_it(scope: Scope) -> None:
    [first] = scope.place(PlaceDefinition(definition=variant(scope)))
    before = [r.id for r in scope.rows()]

    [placed] = scope.place(PlaceEntry(entry=first.entry_id))

    assert placed.existing is True
    assert placed.entry_id == first.entry_id
    assert placed.origin == "asked"
    assert [r.id for r in scope.rows()] == before


def test_pointing_at_an_adjusted_slot_answers_adjusted(scope: Scope) -> None:
    scope.place(PlaceDefinition(definition=variant(scope), replace="balance-week"))

    [placed] = scope.place(PlaceEntry(entry="balance-week"))

    assert placed.existing is True
    assert placed.origin == "adjusted"
    assert len(scope.rows()) == 1


def test_pointing_at_a_hidden_slug_restores_it(scope: Scope) -> None:
    boards.remove_entry(scope.db, scope.editor, "network", scope.path, "emissions")

    [placed] = scope.place(PlaceEntry(entry="emissions"))

    assert placed.existing is True
    assert placed.entry_id == "emissions"
    assert placed.origin == "catalogue"
    assert scope.board().hidden == []
    assert scope.rows() == []


def test_pointing_at_a_skipped_slug_is_a_422_that_writes_nothing(db: Session) -> None:
    record = add_project_record(db, admin_user(db), example_network("ac_dc_meshed"))
    assert record.project is not None
    access = editor_access(record.project)
    [skipped, *_] = boards.board(db, access, "network", record.path).skipped
    assert skipped.skipped == "UNSOLVED"

    with pytest.raises(UnprocessableError, match=f"Item 0.*{skipped.slug}.*UNSOLVED"):
        boards.place_charts(
            db, access, "network", record.path, [PlaceEntry(entry=skipped.slug)], None
        )

    assert db.scalars(select(BoardEntry)).all() == []


def test_pointing_at_an_unknown_entry_is_a_404_that_writes_nothing(
    scope: Scope,
) -> None:
    for entry in ("nope", str(uuid.uuid4())):
        with pytest.raises(NotFoundError, match=r"Item 0 points at .*not on the board"):
            scope.place(PlaceEntry(entry=entry))
        assert scope.rows() == []


def test_a_definition_then_a_bad_entry_writes_nothing(scope: Scope) -> None:
    with pytest.raises(NotFoundError):
        scope.place(
            PlaceDefinition(definition=variant(scope)), PlaceEntry(entry="nope")
        )

    assert scope.rows() == []


def test_a_definition_and_an_entry_in_one_batch_both_land(scope: Scope) -> None:
    placed = scope.place(
        PlaceDefinition(definition=variant(scope)), PlaceEntry(entry="emissions")
    )

    assert [p.existing for p in placed] == [False, True]
    assert placed[1].entry_id == "emissions"
    assert len(scope.rows()) == 1


def test_an_item_with_both_a_definition_and_an_entry_is_rejected(
    scope: Scope,
) -> None:
    adapter = TypeAdapter(PlaceItem)
    definition = variant(scope).model_dump(mode="json")

    with pytest.raises(ValidationError):
        adapter.validate_python({"definition": definition, "entry": "emissions"})
    with pytest.raises(ValidationError):
        adapter.validate_python({"entry": "emissions", "caption": "x"})
    with pytest.raises(ValidationError):
        adapter.validate_python({"entry": ""})


def test_on_a_run_board_a_row_id_resolves_and_a_slug_is_a_404(
    run_scope: RunScope,
) -> None:
    put_file(run_scope.project, "data/a.csv")
    [placed] = run_scope.place(PlaceDefinition(definition=grid("data/a.csv")))

    [pointed] = run_scope.place(PlaceEntry(entry=placed.entry_id))

    assert pointed.existing is True
    assert pointed.entry_id == placed.entry_id
    with pytest.raises(NotFoundError):
        run_scope.place(PlaceEntry(entry="balance-week"))
    assert len(run_scope.rows()) == 1


class MapScope(RunScope):
    """The same project, read as its map board."""

    def __init__(self, db: Session) -> None:
        super().__init__(db)
        self.map_id = str(self.project.id)

    def board(self, access: Access | None = None, scope_id: str | None = None) -> Board:
        return boards.board(
            self.db, access or self.editor, "map", scope_id or self.map_id
        )

    def add(
        self,
        definition: ChartDefinition,
        title: str = "Layer",
        access: Access | None = None,
        scope_id: str | None = None,
    ) -> Board:
        return boards.add_entry(
            self.db,
            access or self.editor,
            "map",
            scope_id or self.map_id,
            AddEntry(definition=definition, title=title),
        )

    def order(self, ids: list[str], access: Access | None = None) -> Board:
        return boards.reorder(self.db, access or self.editor, "map", self.map_id, ids)


@pytest.fixture
def map_scope(db: Session) -> MapScope:
    return MapScope(db)


def table() -> ChartDefinition:
    return parse_definition(
        {
            "source": "table",
            "files": ["data/a.csv"],
            "query": {"variable": "cost", "x": "technology"},
        }
    )


def test_an_empty_map_board_is_named_map(map_scope: MapScope) -> None:
    board = map_scope.board()

    assert (board.scope_kind, board.scope_id) == ("map", map_scope.map_id)
    assert board.name == "Map"
    assert board.figures == []


def test_adding_a_layer_stores_it_titled_with_origin_added(
    map_scope: MapScope,
) -> None:
    put_file(map_scope.project, "data/a.csv")

    board = map_scope.add(grid("data/a.csv"), title="Buses")

    [figure] = board.figures
    assert (figure.title, figure.origin) == ("Buses", "added")
    [row] = map_scope.rows()
    assert (row.title, row.origin.value) == ("Buses", "added")


def test_adding_the_same_layer_again_is_a_no_op(map_scope: MapScope) -> None:
    put_file(map_scope.project, "data/a.csv")
    first = map_scope.add(grid("data/a.csv"), title="Buses")

    again = map_scope.add(grid("data/a.csv"), title="Other title")

    assert again == first
    assert len(map_scope.rows()) == 1


def test_a_table_chart_and_a_network_chart_are_refused(
    map_scope: MapScope, scope: Scope
) -> None:
    put_file(map_scope.project, "data/a.csv")

    with pytest.raises(UnprocessableError, match="map layer"):
        map_scope.add(table())
    with pytest.raises(UnprocessableError, match="map layer"):
        map_scope.add(scope.figure("balance-week").definition)
    assert map_scope.rows() == []


def test_a_missing_layer_file_is_a_404(map_scope: MapScope) -> None:
    with pytest.raises(NotFoundError):
        map_scope.add(grid("data/nope.csv"))


def test_a_foreign_map_scope_id_is_a_404(map_scope: MapScope, db: Session) -> None:
    other = MapScope(db)

    with pytest.raises(NotFoundError, match="Map"):
        map_scope.board(scope_id=other.map_id)
    with pytest.raises(NotFoundError):
        map_scope.add(grid(), scope_id=other.map_id)


def add_two(map_scope: MapScope) -> list[str]:
    put_file(map_scope.project, "data/a.csv")
    put_file(map_scope.project, "data/b.csv")
    map_scope.add(grid("data/a.csv"), title="A")
    board = map_scope.add(grid("data/b.csv"), title="B")
    return [f.entry_id for f in board.figures]


def test_reorder_rewrites_positions(map_scope: MapScope) -> None:
    first, second = add_two(map_scope)

    board = map_scope.order([second, first])

    assert [f.title for f in board.figures] == ["B", "A"]
    assert [str(r.id) for r in map_scope.rows()] == [second, first]
    assert [r.position for r in map_scope.rows()] == [0, 1]


def test_reorder_ignores_an_appended_row_the_board_does_not_draw(
    map_scope: MapScope,
) -> None:
    first, second = add_two(map_scope)
    hidden = next(r for r in map_scope.rows() if str(r.id) == first)
    hidden.definition = None
    hidden.fingerprint = None
    map_scope.db.commit()

    board = map_scope.order([second])

    assert [f.entry_id for f in board.figures] == [second]


def test_a_partial_or_foreign_order_is_a_422(map_scope: MapScope) -> None:
    first, second = add_two(map_scope)

    for ids in ([first], [first, first], [first, second, "x"], [first, "x"]):
        with pytest.raises(UnprocessableError):
            map_scope.order(ids)
    assert [str(r.id) for r in map_scope.rows()] == [first, second]


def test_remove_deletes_a_map_layer(map_scope: MapScope) -> None:
    first, _ = add_two(map_scope)

    board = boards.remove_entry(
        map_scope.db, map_scope.editor, "map", map_scope.map_id, first
    )

    assert [f.title for f in board.figures] == ["B"]
    assert len(map_scope.rows()) == 1


def test_the_map_version_follows_a_bound_file_state(map_scope: MapScope) -> None:
    path = put_file(map_scope.project, "data/a.csv", b"one")
    map_scope.add(grid("data/a.csv"))
    before = map_scope.board().version

    path.write_bytes(b"three")

    assert map_scope.board().version != before


def test_a_viewer_reads_the_map_but_cannot_add_or_reorder(
    map_scope: MapScope,
) -> None:
    put_file(map_scope.project, "data/a.csv")
    map_scope.board(map_scope.viewer)

    with pytest.raises(ForbiddenError):
        map_scope.add(grid("data/a.csv"), access=map_scope.viewer)
    with pytest.raises(ForbiddenError):
        map_scope.order([], access=map_scope.viewer)
    assert map_scope.rows() == []


def capacity_map(path: str) -> ChartDefinition:
    return parse_definition({"source": "capacity_map", "networks": [path]})


def add_network(map_scope: MapScope, rel: str = "networks/a.record") -> str:
    add_record_network(map_scope.project, rel, solved(example_network("ac_dc_meshed")))
    return rel


def test_a_capacity_map_of_a_project_network_goes_on_the_map(
    map_scope: MapScope,
) -> None:
    rel = add_network(map_scope)

    board = map_scope.add(capacity_map(rel), title="Capacity")

    assert [f.title for f in board.figures] == ["Capacity"]
    assert len(map_scope.rows()) == 1


def test_a_capacity_map_of_a_network_the_project_lacks_is_a_404(
    map_scope: MapScope,
) -> None:
    with pytest.raises(NotFoundError):
        map_scope.add(capacity_map("networks/nope.record"))
    assert map_scope.rows() == []


def test_a_statistics_chart_is_still_refused_on_the_map(
    map_scope: MapScope, scope: Scope
) -> None:
    add_network(map_scope)

    with pytest.raises(UnprocessableError, match="capacity maps"):
        map_scope.add(scope.figure("balance-week").definition)
    assert map_scope.rows() == []


def test_the_map_version_follows_a_bound_networks_record_version(
    map_scope: MapScope,
) -> None:
    rel = add_network(map_scope)
    map_scope.add(capacity_map(rel))
    before = map_scope.board().version
    assert map_scope.board().version == before

    manifest = project_dir(map_scope.project) / rel / "manifest.json"
    os.utime(manifest, ns=(1, 1))

    assert map_scope.board().version != before


def test_figure_reads_a_catalogue_slot_by_slug(scope: Scope) -> None:
    found = boards.figure(scope.db, scope.editor, "network", scope.path, "balance-week")

    assert found == scope.figure("balance-week")


def test_figure_reads_a_placed_entry_by_its_id(scope: Scope) -> None:
    [placed] = scope.place(PlaceDefinition(definition=variant(scope, fold=5)))

    found = boards.figure(
        scope.db, scope.editor, "network", scope.path, placed.entry_id
    )

    assert found.entry_id == placed.entry_id
    assert found.definition == variant(scope, fold=5)


def test_figure_of_an_unknown_entry_is_not_found(scope: Scope) -> None:
    with pytest.raises(NotFoundError):
        boards.figure(scope.db, scope.editor, "network", scope.path, "nope")
