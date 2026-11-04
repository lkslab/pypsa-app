"""The `{python}` cells of a report and their stored outputs.

`extract_cells` mirrors the frontend's `collectCellCodes`: the same fences
make the same cells. The `report_cells` rows hold each cell's hash, code and outputs.
"""

from __future__ import annotations

import hashlib
import re
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from pypsa_app.backend.models import ReportCell
from pypsa_app.backend.schemas.report import ReportCellEntry

if TYPE_CHECKING:
    import uuid
    from collections.abc import Sequence

    from sqlalchemy.orm import Session

    from pypsa_app.backend.models import Report

# ── fence extraction ─────────────────────────────────────────────────────────
# Openers must sit at column 0, matching the editor's top-level-only cells.
# The closer tolerates 0-3 spaces.
_FENCE_RE = re.compile(r"^(`{3,}(?=[^`]*$)|~{3,})")
_PYTHON_CELL_RE = re.compile(r"^\{python\}")


def _cell_hash(code: str) -> str:
    """SHA-256 hex of `code` with one trailing newline stripped."""
    return hashlib.sha256(code.removesuffix("\n").encode()).hexdigest()


def extract_cells(markdown: str) -> list[dict[str, Any]]:
    """Every `{python}` fenced cell in `markdown`, in document order, as
    `{"index", "hash", "code"}` dicts (`cell_run.CellSpec`'s shape).

    Fences not opened with `{python}` at column 0 are skipped. `code` is the
    body's lines joined with `\\n`, no trailing newline.
    """
    cells: list[dict[str, Any]] = []
    fence: str | None = None
    body: list[str] | None = None
    index = 0

    def _close() -> None:
        nonlocal index
        if body is not None:
            code = "\n".join(body)
            cells.append({"index": index, "hash": _cell_hash(code), "code": code})
            index += 1

    for line in markdown.split("\n"):
        if fence is None:
            opener = _FENCE_RE.match(line)
            if not opener:
                continue
            fence = opener.group(1)
            info = line[opener.end() :].strip()
            body = [] if _PYTHON_CELL_RE.match(info) else None
            continue
        closer = re.fullmatch(
            rf" {{0,3}}{re.escape(fence[0])}{{{len(fence)},}}\s*", line
        )
        if closer:
            _close()
            fence = None
            body = None
            continue
        if body is not None:
            body.append(line)

    if fence is not None:  # an unclosed fence runs to the end of the document
        _close()
    return cells


# ── stale-carry-over ─────────────────────────────────────────────────────────
def _carry_over(
    previous: Sequence[ReportCell], cells: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Per position of `cells`, the `{"hash", "code", "outputs", "stale"}` to store.

    A hash match (nth among equals) keeps its outputs and staleness, an unmatched cell
    takes the unclaimed previous row at its position as stale, else starts fresh.
    """
    carried: list[tuple[list[dict[str, Any]], bool]] = [([], False)] * len(cells)
    matched = [False] * len(cells)
    consumed = [False] * len(previous)

    by_hash: dict[str, list[int]] = {}
    for i, row in enumerate(previous):
        by_hash.setdefault(row.hash, []).append(i)
    cursor: dict[str, int] = {}

    for position, cell in enumerate(cells):
        indices = by_hash.get(cell["hash"])
        if not indices:
            continue
        seen = cursor.get(cell["hash"], 0)
        if seen >= len(indices):
            continue
        cursor[cell["hash"]] = seen + 1
        idx = indices[seen]
        consumed[idx] = True
        carried[position] = (previous[idx].outputs, previous[idx].stale)
        matched[position] = True

    for position in range(len(cells)):
        if matched[position]:
            continue
        if position < len(previous) and not consumed[position]:
            consumed[position] = True
            carried[position] = (previous[position].outputs, True)

    return [
        {
            "hash": cell["hash"],
            "code": cell["code"],
            "outputs": outputs,
            "stale": stale,
        }
        for cell, (outputs, stale) in zip(cells, carried, strict=True)
    ]


def seed_cells(db: Session, report: Report, cells: list[dict[str, Any]]) -> None:
    """Bring `report`'s cell rows in line with `cells`, keeping the outputs
    `_carry_over` matches. Updates rows in place, inserts missing positions and
    drops positions past the new count. Does not commit.
    """
    previous = list(report.cells)
    entries = _carry_over(previous, cells)
    for position, entry in enumerate(entries):
        if position < len(previous):
            row = previous[position]
            row.hash = entry["hash"]
            row.code = entry["code"]
            row.outputs = entry["outputs"]
            row.stale = entry["stale"]
        else:
            report.cells.append(ReportCell(position=position, **entry))
    del report.cells[len(entries) :]
    db.flush()


def read_cells(db: Session, report_id: uuid.UUID) -> list[ReportCellEntry]:
    """The report's cell rows in position order, `[]` without any."""
    rows = db.scalars(
        select(ReportCell)
        .where(ReportCell.report_id == report_id)
        .order_by(ReportCell.position)
    )
    return [
        ReportCellEntry(hash=r.hash, outputs=r.outputs, stale=r.stale) for r in rows
    ]
