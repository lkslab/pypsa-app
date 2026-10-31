"""The `{python}` cells of a report and their outputs sidecar.

`extract_cells` mirrors the frontend's `collectCellCodes`: the same fences
make the same cells. The sidecar holds each cell's hash and outputs.
"""

from __future__ import annotations

import hashlib
import re
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.schemas.report import ReportCellEntry
from pypsa_app.backend.workdir.paths import read_report_outputs, write_report_outputs

if TYPE_CHECKING:
    import uuid

    from pypsa_app.backend.models import Project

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
    previous: dict[str, Any] | None, cells: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """The sidecar's fresh `cells` list, positionally rebuilt over `cells`.

    A hash match (nth among equals, each previous entry used once) wins. An
    unmatched cell falls back to the unclaimed previous entry at its position,
    shown stale. Anything else starts fresh.
    """
    prev_cells: list[dict[str, Any]] = list((previous or {}).get("cells") or [])
    matched: list[dict[str, Any] | None] = [None] * len(cells)
    consumed = [False] * len(prev_cells)

    by_hash: dict[str, list[int]] = {}
    for i, entry in enumerate(prev_cells):
        by_hash.setdefault(entry["hash"], []).append(i)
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
        matched[position] = {
            "hash": cell["hash"],
            "outputs": prev_cells[idx]["outputs"],
        }

    for position, cell in enumerate(cells):
        if matched[position] is not None:
            continue
        if position < len(prev_cells) and not consumed[position]:
            consumed[position] = True
            matched[position] = dict(prev_cells[position])
        else:
            matched[position] = {"hash": cell["hash"], "outputs": []}

    return [entry for entry in matched if entry is not None]


def seed_cells(
    project: Project, report_id: uuid.UUID, cells: list[dict[str, Any]]
) -> None:
    """Rewrite the sidecar over `cells`, keeping the outputs `_carry_over` matches."""
    entries = _carry_over(read_report_outputs(project, report_id), cells)
    write_report_outputs(
        project,
        report_id,
        {"cells": [ReportCellEntry.model_validate(e).model_dump() for e in entries]},
    )


def read_cells(project: Project, report_id: uuid.UUID) -> list[ReportCellEntry]:
    """The sidecar's cells, `[]` without a file."""
    data = read_report_outputs(project, report_id)
    return [ReportCellEntry.model_validate(c) for c in (data or {}).get("cells") or []]
