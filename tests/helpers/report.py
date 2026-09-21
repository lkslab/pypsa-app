"""Build a report.md fixture against the TODO-line contract, not an anchor.

Every slot's identity while unfilled is its own `*TODO (<slot-id>): ...*`
line (see `pypsa_app.backend.referee.report._TODO_RE`); filling a slot means
deleting that line and splicing content in its place.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

_TODO_LINE_RE_TEMPLATE = r"^\*TODO \({slot_id}\): .*\*$"


def fill_todo(text: str, slot_id: str, replacement: str) -> str:
    """Delete slot_id's TODO line, splicing replacement in its place."""
    pattern = re.compile(
        _TODO_LINE_RE_TEMPLATE.format(slot_id=re.escape(slot_id)), re.MULTILINE
    )
    new_text, n = pattern.subn(lambda _m: replacement, text, count=1)
    assert n == 1, f"no TODO line for slot {slot_id!r}"
    return new_text


def filled_bullets(n: int, prefix: str) -> str:
    """n bullet lines, e.g. `- problem agreement 0`, `- problem agreement 1`."""
    return "\n".join(f"- {prefix} agreement {i}" for i in range(n))


def figure_file(sdir: Path, name: str) -> str:
    """Write an empty figure file under sdir/figures/<name>/figure.png."""
    fig_dir = sdir / "figures" / name
    fig_dir.mkdir(parents=True)
    (fig_dir / "figure.png").write_bytes(b"")
    return f"figures/{name}/figure.png"
