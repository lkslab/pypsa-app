"""Report cells: `extract_cells`'s fence grammar, the sidecar carry-over rule,
and `seed_cells` / `read_cells` over the outputs sidecar.
"""

import hashlib
import uuid

import pytest
from fastapi import FastAPI
from sqlalchemy.orm import Session

from pypsa_app.backend.api.routes.reports import router as reports_router
from pypsa_app.backend.services.reports import cells
from pypsa_app.backend.workdir.paths import read_report_outputs, write_report_outputs
from tests.helpers.reports import cell_hash, doc
from tests.helpers.users import add_project, admin_user

PRINT_CELL = "print('hi')"
EXPR_CELL = "1 + 1"
FAIL_CELL = "1 / 0"


@pytest.fixture
def app(app_factory) -> FastAPI:
    return app_factory((reports_router, "/reports"), mode="server")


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


def test_carry_over_duplicate_hashes_match_nth_among_equals() -> None:
    # Each new cell claims the previous entry at its own position.
    previous = {
        "cells": [
            {"hash": cell_hash(PRINT_CELL), "outputs": ["first"]},
            {"hash": cell_hash(PRINT_CELL), "outputs": ["second"]},
        ]
    }
    found = [_cell(0, PRINT_CELL), _cell(1, PRINT_CELL)]

    result = cells._carry_over(previous, found)

    assert [e["outputs"] for e in result] == [["first"], ["second"]]


def test_carry_over_positional_fallback_blocked_by_a_claimed_slot() -> None:
    # Position 1's own slot is claimed by position 0's match, so it starts fresh.
    previous = {
        "cells": [
            {"hash": cell_hash(PRINT_CELL), "outputs": ["A"]},
            {"hash": cell_hash(EXPR_CELL), "outputs": ["B"]},
        ]
    }
    found = [_cell(0, EXPR_CELL), _cell(1, FAIL_CELL)]

    result = cells._carry_over(previous, found)

    assert result[0] == {"hash": cell_hash(EXPR_CELL), "outputs": ["B"]}
    assert result[1] == {"hash": cell_hash(FAIL_CELL), "outputs": []}


def test_read_cells_is_empty_without_a_sidecar(db: Session) -> None:
    project = add_project(db, admin_user(db))

    assert cells.read_cells(project, uuid.uuid4()) == []


def test_seed_cells_writes_the_carried_over_entries_to_disk(db: Session) -> None:
    project = add_project(db, admin_user(db))
    report_id = uuid.uuid4()
    write_report_outputs(
        project,
        report_id,
        {"cells": [{"hash": cell_hash(PRINT_CELL), "outputs": [{"kind": "stream"}]}]},
    )

    cells.seed_cells(project, report_id, [_cell(0, EXPR_CELL), _cell(1, PRINT_CELL)])

    data = read_report_outputs(project, report_id)
    assert data is not None
    assert [e["hash"] for e in data["cells"]] == [
        cell_hash(EXPR_CELL),
        cell_hash(PRINT_CELL),
    ]
    assert data["cells"][0]["outputs"] == []
    assert data["cells"][1]["outputs"] == [{"kind": "stream"}]
    assert len(cells.read_cells(project, report_id)) == 2
