"""The boards service over a real record: read, place, remove, restore."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from sqlalchemy import select

from pypsa_app.backend.errors import ForbiddenError, NotFoundError, UnprocessableError
from pypsa_app.backend.models import BoardEntry, ProjectRole
from pypsa_app.backend.schemas.boards import PlaceItem
from pypsa_app.backend.services import boards
from pypsa_app.backend.services.boards.merge import fingerprint
from pypsa_app.backend.services.charts.catalogue import ENTRIES
from pypsa_app.backend.services.charts.definition import parse_definition
from pypsa_app.backend.workdir.record import record_version
from tests.support.networks import add_project_record, example_network, solved
from tests.support.users import admin_user, editor_access

if TYPE_CHECKING:
    import uuid

    from sqlalchemy.orm import Session

    from pypsa_app.backend.schemas.boards import Board, BoardFigure
    from pypsa_app.backend.schemas.charts import ChartDefinition
    from pypsa_app.backend.services.access.policy import Access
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


def test_the_board_carries_the_record_version(scope: Scope) -> None:
    assert scope.board().version == record_version(scope.record.record_dir)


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

    [placed] = scope.place(PlaceItem(definition=variant(scope), caption="why"))

    assert placed.origin == "asked"
    assert placed.existing is False
    assert placed.gist == "why"
    figures = scope.board().figures
    assert len(figures) == before + 1
    assert figures[-1].entry_id == placed.entry_id


def test_placing_a_catalogue_definition_is_a_no_op(scope: Scope) -> None:
    figure = scope.figure("balance-week")

    [placed] = scope.place(PlaceItem(definition=figure.definition))

    assert placed.existing is True
    assert placed.entry_id == "balance-week"
    assert placed.origin == "catalogue"
    assert scope.rows() == []


def test_replacing_a_slug_adjusts_that_slot_in_place(scope: Scope) -> None:
    slugs = [f.slug for f in scope.board().figures]
    original = scope.figure("balance-week").definition

    [placed] = scope.place(PlaceItem(definition=variant(scope), replace="balance-week"))

    assert placed.entry_id == "balance-week"
    assert placed.origin == "adjusted"
    assert [f.slug for f in scope.board().figures] == slugs
    assert fold(scope.figure("balance-week")) == 3

    scope.place(PlaceItem(definition=original, replace="balance-week"))
    assert scope.rows() == []


def test_replacing_a_row_keeps_its_position(scope: Scope) -> None:
    [first, second] = scope.place(
        PlaceItem(definition=variant(scope, fold=3)),
        PlaceItem(definition=variant(scope, fold=4)),
    )
    ids = [f.entry_id for f in scope.board().figures]

    [placed] = scope.place(
        PlaceItem(definition=variant(scope, fold=5), replace=first.entry_id)
    )

    assert placed.entry_id == first.entry_id
    assert placed.origin == "adjusted"
    assert [f.entry_id for f in scope.board().figures] == ids
    assert second.entry_id in ids
    assert fold(scope.figure(first.entry_id)) == 5


def test_remove_hides_a_slot_and_deletes_an_appended_row(scope: Scope) -> None:
    [placed] = scope.place(PlaceItem(definition=variant(scope)))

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
    scope.place(PlaceItem(definition=variant(scope), replace="balance-week"))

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

    [placed] = scope.place(PlaceItem(definition=figure.definition))

    assert placed.existing is True
    assert placed.entry_id == "emissions"
    assert scope.board().hidden == []
    assert scope.rows() == []


def test_placing_a_stale_slug_overrides_fingerprint_keeps_the_override(
    scope: Scope,
) -> None:
    definition = variant(scope)
    stale = scope.new_row_for_test(definition)

    scope.place(PlaceItem(definition=definition))

    kept = next(r for r in scope.rows() if r.id == stale)
    assert kept.slug == "gone"
    assert kept.definition is not None
    assert kept.fingerprint is None


def test_a_bad_item_among_good_ones_writes_nothing(scope: Scope) -> None:
    good = PlaceItem(definition=variant(scope))
    elsewhere = PlaceItem(
        definition=variant(scope).model_copy(update={"networks": ["other.record"]})
    )
    unknown = PlaceItem(definition=variant(scope, fold=4), replace="nope")

    for bad in (elsewhere, unknown):
        with pytest.raises((UnprocessableError, NotFoundError)):
            scope.place(good, bad)
        assert scope.rows() == []


def test_placing_a_file_bound_chart_is_a_422(scope: Scope) -> None:
    item = PlaceItem(
        definition=parse_definition(
            {"source": "grid", "query": {}, "files": ["cutouts/wind.nc"]}
        )
    )

    with pytest.raises(UnprocessableError, match="lives in chat and reports"):
        scope.place(PlaceItem(definition=variant(scope)), item)

    assert scope.rows() == []


def test_a_viewer_gets_403_on_every_write(scope: Scope) -> None:
    item = PlaceItem(definition=variant(scope))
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
