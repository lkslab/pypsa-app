"""Report cells: `extract_cells`'s fence grammar, the carry-over rule, and
`seed_cells` / `read_cells` over the `report_cells` rows.
"""

import hashlib
import uuid

import pytest
from fastapi import APIRouter
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.reports import router as reports_router
from pypsa_app.backend.models import Report, ReportCell
from pypsa_app.backend.services.reports import cells
from tests.support.reports import cell_hash, doc
from tests.support.users import add_project, admin_user

PRINT_CELL = "print('hi')"
EXPR_CELL = "1 + 1"
FAIL_CELL = "1 / 0"


@pytest.fixture
def settings_overrides() -> dict[str, object]:
    """Applied on both database legs, so `db`-only tests run in this mode too."""
    return {"mode": "server"}


@pytest.fixture
def routers() -> tuple[tuple[APIRouter, str], ...]:
    return ((reports_router, "/reports"),)


# ---------------------------------------------------------------------------
# extract_cells
# ---------------------------------------------------------------------------


def test_extract_cells_backtick_fence() -> None:
    found = cells.extract_cells(doc(PRINT_CELL))
    assert found == [{"index": 0, "hash": cell_hash(PRINT_CELL), "code": PRINT_CELL}]


def test_extract_cells_tilde_fence() -> None:
    doc = f"~~~{{python}}\n{PRINT_CELL}\n~~~"
    found = cells.extract_cells(doc)
    assert found == [{"index": 0, "hash": cell_hash(PRINT_CELL), "code": PRINT_CELL}]


def test_extract_cells_info_string_tail_ignored() -> None:
    doc = f"```{{python}} noqa: extra tail\n{PRINT_CELL}\n```"
    found = cells.extract_cells(doc)
    assert len(found) == 1
    assert found[0]["code"] == PRINT_CELL


def test_extract_cells_plain_python_fence_skipped() -> None:
    doc = f"```python\n{PRINT_CELL}\n```"
    assert cells.extract_cells(doc) == []


def test_extract_cells_unclosed_fence_runs_to_eof() -> None:
    doc = f"```{{python}}\n{PRINT_CELL}"
    found = cells.extract_cells(doc)
    assert found == [{"index": 0, "hash": cell_hash(PRINT_CELL), "code": PRINT_CELL}]


def test_extract_cells_hash_strips_only_one_trailing_newline() -> None:
    # Comparing against `cell_hash(x)` would double-strip and hide the bug.
    doc = f"```{{python}}\n{PRINT_CELL}\n\n\n```"
    found = cells.extract_cells(doc)
    assert found[0]["code"] == PRINT_CELL + "\n\n"
    assert found[0]["hash"] == hashlib.sha256((PRINT_CELL + "\n").encode()).hexdigest()


def test_extract_cells_multiple_cells_in_order() -> None:
    markdown = doc(PRINT_CELL, EXPR_CELL)
    found = cells.extract_cells(markdown)
    assert [c["index"] for c in found] == [0, 1]
    assert found[0]["code"] == PRINT_CELL
    assert found[1]["code"] == EXPR_CELL


def test_extract_cells_list_nested_fence_is_not_a_cell() -> None:
    # The editor serializes a list-nested fence at 2 spaces, never a cell.
    doc = f"- item\n  ```{{python}}\n  {PRINT_CELL}\n  ```"
    assert cells.extract_cells(doc) == []


def test_extract_cells_indented_top_level_fence_is_not_a_cell() -> None:
    # Never round-tripped through the editor, an accepted uncovered edge.
    doc = f" ```{{python}}\n{PRINT_CELL}\n```"
    assert cells.extract_cells(doc) == []


# ---------------------------------------------------------------------------
# _carry_over
# ---------------------------------------------------------------------------


def _cell(index: int, code: str) -> dict:
    return {"index": index, "hash": cell_hash(code), "code": code}


def _row(position: int, code: str, outputs: list, *, stale: bool = False) -> ReportCell:
    return ReportCell(
        position=position,
        hash=cell_hash(code),
        code=code,
        outputs=outputs,
        stale=stale,
    )


def test_carry_over_duplicate_hashes_match_nth_among_equals() -> None:
    # Each new cell claims the previous row at its own position.
    previous = [_row(0, PRINT_CELL, ["first"]), _row(1, PRINT_CELL, ["second"])]
    found = [_cell(0, PRINT_CELL), _cell(1, PRINT_CELL)]

    result = cells._carry_over(previous, found)

    assert [e["outputs"] for e in result] == [["first"], ["second"]]
    assert [e["stale"] for e in result] == [False, False]


def test_carry_over_positional_fallback_blocked_by_a_claimed_slot() -> None:
    # Position 1's own slot is claimed by position 0's match, so it starts fresh.
    previous = [_row(0, PRINT_CELL, ["A"]), _row(1, EXPR_CELL, ["B"])]
    found = [_cell(0, EXPR_CELL), _cell(1, FAIL_CELL)]

    result = cells._carry_over(previous, found)

    assert result[0] == {
        "hash": cell_hash(EXPR_CELL),
        "code": EXPR_CELL,
        "outputs": ["B"],
        "stale": False,
    }
    assert result[1] == {
        "hash": cell_hash(FAIL_CELL),
        "code": FAIL_CELL,
        "outputs": [],
        "stale": False,
    }


def test_carry_over_marks_an_edited_cell_stale_and_keeps_its_current_hash() -> None:
    previous = [_row(0, PRINT_CELL, ["old"])]

    result = cells._carry_over(previous, [_cell(0, EXPR_CELL)])

    assert result == [
        {
            "hash": cell_hash(EXPR_CELL),
            "code": EXPR_CELL,
            "outputs": ["old"],
            "stale": True,
        }
    ]


def test_carry_over_keeps_a_stale_row_stale_on_a_hash_match() -> None:
    previous = [_row(0, PRINT_CELL, ["old"], stale=True)]

    result = cells._carry_over(previous, [_cell(0, PRINT_CELL)])

    assert result[0]["stale"] is True


def test_read_cells_is_empty_for_a_report_without_rows(db: Session) -> None:
    assert cells.read_cells(db, uuid.uuid4()) == []


def _report(db: Session) -> Report:
    report = Report(project_id=add_project(db, admin_user(db)).id, name="r", slug="r")
    db.add(report)
    db.commit()
    return report


def test_seed_cells_carries_outputs_onto_rows(db: Session) -> None:
    report = _report(db)
    report.cells = [_row(0, PRINT_CELL, [{"kind": "stream"}])]
    db.commit()

    cells.seed_cells(db, report, [_cell(0, EXPR_CELL), _cell(1, PRINT_CELL)])
    db.commit()

    entries = cells.read_cells(db, report.id)
    assert [e.hash for e in entries] == [cell_hash(EXPR_CELL), cell_hash(PRINT_CELL)]
    assert entries[0].outputs == []
    assert entries[1].outputs == [{"kind": "stream"}]
    assert [e.stale for e in entries] == [False, False]


def test_seed_cells_run_twice_updates_in_place_and_drops_the_tail(db: Session) -> None:
    report = _report(db)
    cells.seed_cells(
        db, report, [_cell(0, PRINT_CELL), _cell(1, EXPR_CELL), _cell(2, FAIL_CELL)]
    )
    db.commit()
    first = db.get(ReportCell, (report.id, 0))
    assert first is not None
    first.outputs = [{"kind": "stream"}]
    db.commit()

    cells.seed_cells(db, report, [_cell(0, FAIL_CELL), _cell(1, PRINT_CELL)])
    db.commit()

    entries = cells.read_cells(db, report.id)
    assert [e.hash for e in entries] == [cell_hash(FAIL_CELL), cell_hash(PRINT_CELL)]
    # The print cell moved from 0 to 1 and keeps its output; the fail cell
    # takes position 0 over the EXPR row by position and is shown stale.
    assert entries[1].outputs == [{"kind": "stream"}]
    assert entries[1].stale is False
    assert db.get(ReportCell, (report.id, 2)) is None
